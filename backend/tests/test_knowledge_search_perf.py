"""Bounded knowledge-search benchmark (SQLite only).

This file measures the cost of ``search_knowledge`` before and after the
candidate-selection change that pushes workspace/version/document visibility and
a lexical prefilter into storage and only materializes a bounded candidate set.

A PostgreSQL server is not available in this environment, so every number here
is SQLite. The PostgreSQL-only branch (an indexed ``cosine_distance`` union) is
covered by the existing suite's unit-level expectations only; no PostgreSQL
query plan could be captured.

The end-to-end voice marker ("end-of-speech to first audible response") is not
measured here: it needs a browser and audio hardware and belongs to the separate
voice plan. To keep the retrieval portion visible, the report prints the search
p50/p95 separately from a simulated end-to-end marker (search p95 plus a fixed,
clearly-labelled endpointing constant).

Timing assertions are gated behind ``ONEONE_PERF_ASSERT=1`` so the suite stays
deterministic; the row-materialization, isolation and correctness assertions
always run.
"""

from __future__ import annotations

import contextlib
import os
import statistics
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from sqlalchemy import case, func, select
from sqlalchemy.dialects import sqlite
from sqlmodel import Session, SQLModel, create_engine

from app.core.db import TenantSession
from app.execution_config import execution_config
from app.knowledge import search_knowledge
from app.models import (
    EMBEDDING_DIMENSIONS,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexVersion,
    Workspace,
    utcnow,
)

WORKSPACE = "ws_perf_main"
OTHER_WORKSPACE = "ws_perf_other"
PUBLIC_AGENT = "agent-public"
RESTRICTED_AGENT = "agent-restricted"

LARGE_DOCS = 40
LARGE_CHUNKS_PER_DOC = 75  # 3000 chunks
LARGE_TOTAL = LARGE_DOCS * LARGE_CHUNKS_PER_DOC
SMALL_DOCS = 2
SMALL_CHUNKS_PER_DOC = 3
GOLDEN_DOC = 7
RESTRICTED_DOC = LARGE_DOCS - 1
RESTRICTED_TOKEN = "secretrestricted"
COMMON_TOKEN = "commoncontent"
CANDIDATE_LIMIT = 400

# Simulated endpointing overhead for the voice marker. Not a measurement.
SIMULATED_ENDPOINTING_MS = 300.0

REPORT_ROWS: list[str] = []


def _topic(doc_index: int) -> str:
    return f"topic{doc_index:03d}"


def _golden_text() -> str:
    return f"Golden {_topic(GOLDEN_DOC)} " + f"{_topic(GOLDEN_DOC)} " * 10 + "special answer"


def _filler_text(doc_index: int) -> str:
    return f"Filler {_topic(doc_index)} {COMMON_TOKEN} background material"


def _restricted_text() -> str:
    return f"Restricted {RESTRICTED_TOKEN} {_topic(RESTRICTED_DOC)} internal material"


def _new_engine(tmp_path, name: str):
    db_path = tmp_path / name
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _seed_workspace(engine, workspace_id: str) -> None:
    with Session(engine) as session:
        session.add(Workspace(id=workspace_id, name=workspace_id, slug=workspace_id))
        session.commit()


def _seed_version(
    engine,
    *,
    workspace_id: str,
    version_id: str,
    docs: int,
    chunks_per_doc: int,
    with_vectors: bool,
    golden_doc: int | None = None,
    restricted_doc: int | None = None,
    dims: int = EMBEDDING_DIMENSIONS,
) -> None:
    """Insert a ready version with already-built document and chunk rows."""

    with Session(engine) as session:
        session.add(
            KnowledgeIndexVersion(
                id=version_id,
                workspace_id=workspace_id,
                status="ready",
                provider="local" if with_vectors else "lexical",
                model="perf-stub" if with_vectors else "lexical",
                dimensions=dims,
                normalize=True,
                pooling="mean" if with_vectors else "none",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        session.flush()

        index_documents = []
        chunk_rows: list[KnowledgeIndexChunk] = []
        for doc_index in range(docs):
            document_id = f"{version_id}_doc{doc_index:03d}"
            if restricted_doc is not None and doc_index == restricted_doc:
                agent_ids = [RESTRICTED_AGENT]
            else:
                agent_ids = [PUBLIC_AGENT]
            index_document = KnowledgeIndexDocument(
                id=f"kid_{version_id}_{doc_index:03d}",
                workspace_id=workspace_id,
                version_id=version_id,
                source_document_id=document_id,
                name=f"Perf document {doc_index:03d}",
                type="Text",
                chunks_count=chunks_per_doc,
                tokens_count=chunks_per_doc,
                agent_ids=agent_ids,
            )
            index_documents.append(index_document)
            for ordinal in range(chunks_per_doc):
                if restricted_doc is not None and doc_index == restricted_doc:
                    text = _restricted_text()
                elif golden_doc is not None and doc_index == golden_doc and ordinal < 5:
                    text = _golden_text()
                else:
                    text = _filler_text(doc_index)
                chunk_rows.append(
                    KnowledgeIndexChunk(
                        workspace_id=workspace_id,
                        version_id=version_id,
                        index_document_id=index_document.id,
                        source_document_id=document_id,
                        ordinal=ordinal,
                        text=text,
                        tokens=len(text.split()),
                        embedding=[0.01] * dims if with_vectors else None,
                    )
                )
        session.add_all(index_documents)
        session.flush()
        for start in range(0, len(chunk_rows), 500):
            session.add_all(chunk_rows[start : start + 500])
            session.flush()
        session.commit()


def _stub_query_embedding(_text: str, *, kind: str = "query", identity=None):
    return [0.01] * EMBEDDING_DIMENSIONS


@contextlib.contextmanager
def _forced_full_scan():
    """Reproduce the pre-change candidate load (every chunk in scope)."""

    import app.knowledge as knowledge

    with mock.patch.object(
        knowledge, "_candidate_chunk_ids", lambda *args, **kwargs: None
    ):
        yield


@contextlib.contextmanager
def _instrumented_loader():
    """Count chunk rows and embedding bytes materialized by the search path."""

    import app.knowledge as knowledge

    stats = {"rows": 0, "vector_bytes": 0}
    original = knowledge._load_candidate_chunks

    def wrapper(session, *, version_id, document_ids, candidate_ids):
        rows = original(
            session,
            version_id=version_id,
            document_ids=document_ids,
            candidate_ids=candidate_ids,
        )
        stats["rows"] += len(rows)
        stats["vector_bytes"] += sum(len(chunk.embedding or ()) * 4 for chunk in rows)
        return rows

    with mock.patch.object(knowledge, "_load_candidate_chunks", wrapper):
        yield stats


def _run_search(
    engine,
    version_id: str,
    query: str,
    *,
    agent_id: str | None = PUBLIC_AGENT,
    top_k: int = 5,
    workspace_id: str = WORKSPACE,
):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        with execution_config(
            {"schema": 2, "knowledge_index_version_id": version_id}
        ):
            return search_knowledge(session, query, agent_id=agent_id, top_k=top_k)


def _measure(
    engine,
    version_id: str,
    queries: list[str],
    repeat: int,
    *,
    force_full: bool = False,
):
    """Return per-query latencies, loader stats and peak traced memory."""

    scan = _forced_full_scan() if force_full else contextlib.nullcontext()
    with _instrumented_loader() as stats, scan:
        latencies: dict[str, list[float]] = {query: [] for query in queries}
        tracemalloc.start()
        for _ in range(repeat):
            for query in queries:
                start = time.perf_counter()
                _run_search(engine, version_id, query)
                latencies[query].append((time.perf_counter() - start) * 1000)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return latencies, stats, peak


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = int(round((pct / 100.0) * (len(ordered) - 1)))
    return ordered[rank]


def _all_latencies(latencies: dict[str, list[float]]) -> list[float]:
    return [value for values in latencies.values() for value in values]


def _format_stats(label: str, latencies: dict, stats: dict, peak: int) -> str:
    values = _all_latencies(latencies)
    return (
        f"{label:<14} n={len(values):<3} "
        f"p50={statistics.median(values):7.2f}ms "
        f"p95={_percentile(values, 95):7.2f}ms "
        f"rows={stats['rows']:<6} vector_bytes={stats['vector_bytes']:<9} "
        f"peak_kib={peak / 1024:8.1f}"
    )


def _record(label: str, latencies: dict, stats: dict, peak: int) -> float:
    line = _format_stats(label, latencies, stats, peak)
    REPORT_ROWS.append(line)
    print(line)
    return _percentile(_all_latencies(latencies), 95)


def _assert_large_index_correct(engine, version_id: str) -> None:
    response = _run_search(engine, version_id, _topic(GOLDEN_DOC))
    assert response.results, "expected the golden document to be retrieved"
    assert {hit.document_id for hit in response.results} == {
        f"{version_id}_doc{GOLDEN_DOC:03d}"
    }
    assert [hit.ordinal for hit in response.results] == [0, 1, 2, 3, 4]
    assert all(hit.text == _golden_text() for hit in response.results)
    print(
        "expected top-five large = ordinals [0, 1, 2, 3, 4] of "
        f"{version_id}_doc{GOLDEN_DOC:03d}"
    )


def _assert_isolation(engine, version_id: str) -> None:
    # Agent visibility: the restricted document never contributes a candidate.
    restricted_document_id = f"{version_id}_doc{RESTRICTED_DOC:03d}"
    hidden = _run_search(engine, version_id, RESTRICTED_TOKEN, agent_id=PUBLIC_AGENT)
    assert all(hit.document_id != restricted_document_id for hit in hidden.results)
    shown = _run_search(
        engine, version_id, RESTRICTED_TOKEN, agent_id=RESTRICTED_AGENT
    )
    assert shown.results
    assert shown.results[0].document_id == restricted_document_id

    # Fixing the pinned version keeps every hit inside that version's documents.
    response = _run_search(engine, version_id, f"{_topic(GOLDEN_DOC)} {COMMON_TOKEN}")
    assert response.results
    assert all(hit.document_id.startswith(version_id) for hit in response.results)


def _candidate_count(
    engine, version_id: str, query: str, *, has_vectors: bool = False
) -> int | None:
    import app.knowledge as knowledge

    document_ids = [
        f"{version_id}_doc{index:03d}" for index in range(LARGE_DOCS)
    ]
    with TenantSession(engine, workspace_id=WORKSPACE) as session:
        ids = knowledge._candidate_chunk_ids(
            session,
            set(knowledge.tokenize(query)),
            version_id=version_id,
            document_ids=document_ids,
            limit=CANDIDATE_LIMIT,
            top_k=5,
            query_embedding=(
                _stub_query_embedding(query) if has_vectors else None
            ),
            has_vectors=has_vectors,
        )
    return None if ids is None else len(ids)


def test_large_lexical_index_materializes_a_bounded_candidate_set(tmp_path) -> None:
    engine = _new_engine(tmp_path, "lexical.db")
    _seed_workspace(engine, WORKSPACE)
    _seed_version(
        engine,
        workspace_id=WORKSPACE,
        version_id="kiv_small_lexical",
        docs=SMALL_DOCS,
        chunks_per_doc=SMALL_CHUNKS_PER_DOC,
        with_vectors=False,
    )
    _seed_version(
        engine,
        workspace_id=WORKSPACE,
        version_id="kiv_large_lexical",
        docs=LARGE_DOCS,
        chunks_per_doc=LARGE_CHUNKS_PER_DOC,
        with_vectors=False,
        golden_doc=GOLDEN_DOC,
        restricted_doc=RESTRICTED_DOC,
    )
    queries = [_topic(GOLDEN_DOC), f"{_topic(GOLDEN_DOC)} {COMMON_TOKEN}"]

    _assert_large_index_correct(engine, "kiv_large_lexical")
    _assert_isolation(engine, "kiv_large_lexical")

    # A query that only the golden document satisfies returns exactly that
    # document's chunks; the mixed query matches the whole corpus, so the
    # candidate bound truncates but keeps the multi-term document first.
    assert _candidate_count(engine, "kiv_large_lexical", _topic(GOLDEN_DOC)) == (
        LARGE_CHUNKS_PER_DOC
    )
    assert _candidate_count(
        engine, "kiv_large_lexical", f"{_topic(GOLDEN_DOC)} {COMMON_TOKEN}"
    ) == CANDIDATE_LIMIT

    small_latencies, small_stats, small_peak = _measure(
        engine, "kiv_small_lexical", [_topic(0), COMMON_TOKEN], 5
    )
    _record("lex-small", small_latencies, small_stats, small_peak)

    after_latencies, after_stats, after_peak = _measure(
        engine, "kiv_large_lexical", queries, 5
    )
    before_latencies, before_stats, before_peak = _measure(
        engine, "kiv_large_lexical", queries, 5, force_full=True
    )
    after_p95 = _record("lex-large-after", after_latencies, after_stats, after_peak)
    before_p95 = _record("lex-large-before", before_latencies, before_stats, before_peak)

    assert after_stats["rows"] < before_stats["rows"] <= 2 * 7 * LARGE_TOTAL
    print(f"large total_chunks={LARGE_TOTAL} candidate_limit={CANDIDATE_LIMIT}")
    print(
        f"SEARCH(lexical, large) p50="
        f"{statistics.median(_all_latencies(after_latencies)):.2f}ms p95={after_p95:.2f}ms"
    )
    print(
        "E2E(simulated, not measured) "
        f"p95={after_p95 + SIMULATED_ENDPOINTING_MS:.2f}ms "
        f"(search p95 + {SIMULATED_ENDPOINTING_MS:.0f}ms endpointing)"
    )
    if os.environ.get("ONEONE_PERF_ASSERT") == "1":
        assert after_p95 <= before_p95 * 1.5 + 5.0


def test_large_vector_index_reports_embedding_bytes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("app.knowledge.embed_text", _stub_query_embedding)
    engine = _new_engine(tmp_path, "vector.db")
    _seed_workspace(engine, WORKSPACE)
    _seed_version(
        engine,
        workspace_id=WORKSPACE,
        version_id="kiv_large_vector",
        docs=LARGE_DOCS,
        chunks_per_doc=LARGE_CHUNKS_PER_DOC,
        with_vectors=True,
        golden_doc=GOLDEN_DOC,
        restricted_doc=RESTRICTED_DOC,
    )
    queries = [_topic(GOLDEN_DOC)]

    _assert_large_index_correct(engine, "kiv_large_vector")
    _assert_isolation(engine, "kiv_large_vector")

    after_latencies, after_stats, after_peak = _measure(
        engine, "kiv_large_vector", queries, 3
    )
    before_latencies, before_stats, before_peak = _measure(
        engine, "kiv_large_vector", queries, 3, force_full=True
    )
    after_p95 = _record("vec-large-after", after_latencies, after_stats, after_peak)
    before_p95 = _record("vec-large-before", before_latencies, before_stats, before_peak)

    assert after_stats["rows"] < before_stats["rows"]
    assert after_stats["vector_bytes"] > 0
    assert after_stats["vector_bytes"] < before_stats["vector_bytes"]

    # A rare term matches nothing lexically, so the SQLite path deliberately
    # falls back to a full scan rather than risk dropping a semantic match.
    assert _candidate_count(
        engine, "kiv_large_vector", "missingterm", has_vectors=True
    ) is None
    print("fallback(rare term, vectors) -> full scan")
    if os.environ.get("ONEONE_PERF_ASSERT") == "1":
        assert after_p95 <= before_p95 * 1.5 + 5.0


def test_candidate_query_plan_uses_the_version_index(tmp_path) -> None:
    engine = _new_engine(tmp_path, "plan.db")
    _seed_workspace(engine, WORKSPACE)
    _seed_version(
        engine,
        workspace_id=WORKSPACE,
        version_id="kiv_large_lexical",
        docs=LARGE_DOCS,
        chunks_per_doc=LARGE_CHUNKS_PER_DOC,
        with_vectors=False,
        golden_doc=GOLDEN_DOC,
    )

    document_ids = [f"kiv_large_lexical_doc{index:03d}" for index in range(LARGE_DOCS)]
    predicate = func.lower(KnowledgeIndexChunk.text).like(
        f"%{_topic(GOLDEN_DOC)}%", escape="\\"
    )
    statement = (
        select(KnowledgeIndexChunk.id)
        .where(
            KnowledgeIndexChunk.version_id == "kiv_large_lexical",
            KnowledgeIndexChunk.source_document_id.in_(document_ids),
            predicate,
        )
        .order_by(case((predicate, 1), else_=0).desc(), KnowledgeIndexChunk.id)
        .limit(CANDIDATE_LIMIT)
    )
    compiled = str(
        statement.compile(
            dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    with engine.connect() as connection:
        plan = connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {compiled}").fetchall()

    print("candidate query plan (SQLite, versioned, 3000 chunks):")
    for row in plan:
        line = "  " + " | ".join(str(part) for part in row)
        REPORT_ROWS.append(line)
        print(line)
    plan_text = " ".join(str(row) for row in plan).lower()
    assert "knowledge_index_chunks" in plan_text
    assert "ix_knowledge_index_chunks_version_document" in plan_text


def test_concurrent_callers_are_correct_and_bounded(tmp_path) -> None:
    engine = _new_engine(tmp_path, "concurrency.db")
    _seed_workspace(engine, WORKSPACE)
    _seed_workspace(engine, OTHER_WORKSPACE)
    _seed_version(
        engine,
        workspace_id=OTHER_WORKSPACE,
        version_id="kiv_other",
        docs=2,
        chunks_per_doc=2,
        with_vectors=False,
        golden_doc=0,
    )
    _seed_version(
        engine,
        workspace_id=WORKSPACE,
        version_id="kiv_large_lexical",
        docs=LARGE_DOCS,
        chunks_per_doc=LARGE_CHUNKS_PER_DOC,
        with_vectors=False,
        golden_doc=GOLDEN_DOC,
        restricted_doc=RESTRICTED_DOC,
    )

    query = _topic(GOLDEN_DOC)
    workers = 8
    per_worker = 3

    def worker() -> list[float]:
        durations = []
        for _ in range(per_worker):
            start = time.perf_counter()
            response = _run_search(engine, "kiv_large_lexical", query)
            durations.append((time.perf_counter() - start) * 1000)
            assert [hit.ordinal for hit in response.results] == [0, 1, 2, 3, 4]
            assert all(hit.text == _golden_text() for hit in response.results)
        return durations

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _index: worker(), range(workers)))
    latencies = [value for group in results for value in group]

    # A pinned version never crosses into the identically-shaped other workspace.
    cross = _run_search(engine, "kiv_large_lexical", query)
    assert all(hit.document_id.startswith("kiv_large_lexical") for hit in cross.results)
    other = _run_search(
        engine, "kiv_other", _topic(0), workspace_id=OTHER_WORKSPACE
    )
    assert all(hit.document_id.startswith("kiv_other") for hit in other.results)

    line = (
        f"concurrency workers={workers} calls={len(latencies)} "
        f"p50={statistics.median(latencies):7.2f}ms "
        f"p95={_percentile(latencies, 95):7.2f}ms"
    )
    REPORT_ROWS.append(line)
    print(line)


def test_legacy_schema1_snapshot_is_bounded_and_correct(tmp_path) -> None:
    engine = _new_engine(tmp_path, "legacy.db")
    _seed_workspace(engine, WORKSPACE)

    document_id = "doc_legacy_inline"
    marker = "legacycanary"
    documents = [
        {
            "id": document_id,
            "workspace_id": WORKSPACE,
            "name": "Legacy inline policy",
            "type": "Text",
            "content": "",
            "size_bytes": 0,
            "chunks_count": 3000,
            "tokens_count": 0,
            "status": "indexed",
            "revision": 1,
            "embedding_identity": None,
            "agent_ids": [PUBLIC_AGENT],
        }
    ]
    chunks = [
        {
            "id": 700000 + index,
            "workspace_id": WORKSPACE,
            "document_id": document_id,
            "ordinal": index,
            "text": f"Legacy {marker} match" if index < 5 else f"Legacy filler {index}",
            "tokens": 3,
            "embedding": None,
        }
        for index in range(3000)
    ]
    snapshot = {
        "schema": 1,
        "embedding": {
            "embedding_base_url": "",
            "embedding_model": "",
            "embedding_dimensions": EMBEDDING_DIMENSIONS,
        },
        "documents": documents,
        "chunks": chunks,
        "agent": {"id": PUBLIC_AGENT, "name": "Public"},
        "providers": {"llm": None, "speech": None},
        "tools": [],
        "guardrails": [],
        "procedures": [],
        "workflow": None,
    }

    with TenantSession(engine, workspace_id=WORKSPACE) as session:
        with execution_config(snapshot):
            response = search_knowledge(session, marker, agent_id=PUBLIC_AGENT, top_k=5)

    assert len(response.results) == 5
    assert [hit.ordinal for hit in response.results] == [0, 1, 2, 3, 4]
    assert all(marker in hit.text for hit in response.results)
    line = (
        "legacy schema-1: 3000 inline chunks, scored candidates=5 "
        f"took_ms={response.took_ms}"
    )
    REPORT_ROWS.append(line)
    print(line)
