"""Exercise the real local CPU e5 model through ingestion, versioning and retrieval.

Run from the repository root after provisioning the pinned model cache:

    backend/.venv/Scripts/python.exe scripts/check_local_embeddings.py

The script uses a disposable SQLite database, makes no network/model-download calls and
fails when any English/Hindi top-1 assertion does not hold.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

WORKSPACE = "ws_local_embedding_check"
DOCUMENTS = {
    "doc_en_hours": (
        "English office hours",
        "Our office is open Monday through Friday, 9am to 6pm India Standard Time. "
        "We are closed on public holidays.",
    ),
    "doc_hi_hours": (
        "कार्यालय समय",
        "हमारा कार्यालय सोमवार से शुक्रवार, सुबह 9 बजे से शाम 6 बजे तक खुला रहता है। "
        "सार्वजनिक अवकाश के दिन कार्यालय बंद रहता है।",
    ),
    "doc_en_refunds": (
        "Refund policy",
        "Refunds are processed within five business days to the original payment method. "
        "Contact billing with your order number.",
    ),
    "doc_hi_refunds": (
        "धनवापसी नीति",
        "वापसी की राशि पांच कार्यदिवसों के भीतर मूल भुगतान विधि में जमा की जाती है। "
        "अपने ऑर्डर नंबर के साथ बिलिंग टीम से संपर्क करें।",
    ),
}
QUERIES = (
    ("What are your office hours?", "doc_en_hours"),
    ("कार्यालय कब खुला रहता है?", "doc_hi_hours"),
    ("How long does a refund take?", "doc_en_refunds"),
    ("धनवापसी में कितना समय लगता है?", "doc_hi_refunds"),
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def rss_mb() -> float | None:
    try:
        import psutil
    except ImportError:
        return None
    return round(psutil.Process().memory_info().rss / 1024 / 1024, 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-dir",
        default=os.environ.get(
            "ONEONE_EMBEDDING_LOCAL_MODEL_PATH",
            str(BACKEND / "models" / "multilingual-e5-base"),
        ),
    )
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    model_dir = Path(args.model_dir).expanduser()
    model_path = model_dir / "model_quantized.onnx"
    tokenizer_path = model_dir / "tokenizer.json"
    if not model_path.is_file() or not tokenizer_path.is_file():
        print(
            f"Pinned model cache is missing under {model_dir}. "
            "Run `python -m app.model_provision` or set --model-dir.",
            file=sys.stderr,
        )
        return 2

    with tempfile.TemporaryDirectory(prefix="oneone-e5-check-") as temporary:
        database = Path(temporary) / "check.db"
        os.environ["ONEONE_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
        os.environ["ONEONE_EMBEDDING_PROVIDER"] = "local"
        os.environ["ONEONE_EMBEDDING_LOCAL_MODEL_PATH"] = str(model_dir)
        os.environ["ONEONE_EMBEDDING_BATCH_SIZE"] = "8"
        os.environ["ONEONE_REDIS_URL"] = ""

        from sqlmodel import SQLModel, create_engine, select

        from app.core.config import get_settings

        get_settings.cache_clear()

        from app.core.db import TenantSession
        from app.embeddings import (
            clear_embedding_cache,
            current_embedding_identity,
            embed_text,
            warm_embedding_model,
        )
        from app.execution_config import execution_config
        from app.knowledge import search_knowledge
        from app.knowledge_indexes import process_index_job
        from app.knowledge_jobs import create_job, process_job
        from app.models import (
            KnowledgeDocument,
            KnowledgeIndex,
            KnowledgeIndexJob,
            KnowledgeIndexVersion,
            KnowledgeJob,
            Workspace,
            utcnow,
        )
        from app.publication import AgentRelease  # noqa: F401 - register metadata

        clear_embedding_cache()
        engine = create_engine(
            f"sqlite:///{database.as_posix()}", connect_args={"check_same_thread": False}
        )
        SQLModel.metadata.create_all(engine)
        with TenantSession(engine, workspace_id=WORKSPACE) as session:
            session.add(Workspace(id=WORKSPACE, name="E5 check", slug="e5-check"))
            session.commit()

        result: dict = {
            "model": {
                "path": str(model_dir),
                "bytes": model_path.stat().st_size,
                "sha256": sha256(model_path),
                "tokenizer_bytes": tokenizer_path.stat().st_size,
                "tokenizer_sha256": sha256(tokenizer_path),
                "config_sha256": sha256(model_dir / "config.json"),
            },
            "timings": {},
            "memory": {},
            "retrieval": [],
        }

        started = time.perf_counter()
        result["warmup_loaded"] = warm_embedding_model()
        result["timings"]["model_warmup_s"] = round(time.perf_counter() - started, 3)
        result["identity"] = current_embedding_identity().as_dict()
        result["memory"]["rss_after_load_mb"] = rss_mb()
        vector = embed_text("query: retrieval check", kind="query")
        result["vector_norm"] = round(sum(value * value for value in vector) ** 0.5, 6)
        result["vector_dimensions"] = len(vector)

        started = time.perf_counter()
        with TenantSession(engine, workspace_id=WORKSPACE) as session:
            for document_id, (name, content) in DOCUMENTS.items():
                now = utcnow()
                session.add(
                    KnowledgeDocument(
                        id=document_id,
                        name=name,
                        type="Text",
                        content=content,
                        size_bytes=len(content.encode("utf-8")),
                        status="processing",
                        revision=1,
                        agent_ids=[],
                        created_at=now,
                        updated_at=now,
                    )
                )
                session.flush()
                create_job(
                    session,
                    workspace_id=WORKSPACE,
                    document_id=document_id,
                    operation="create",
                    document_revision=1,
                    source_kind="document",
                    now=now,
                )
            session.commit()
        result["timings"]["document_create_s"] = round(time.perf_counter() - started, 3)

        started = time.perf_counter()
        while True:
            with TenantSession(engine, workspace_id=WORKSPACE) as session:
                queued = session.exec(
                    select(KnowledgeJob).where(KnowledgeJob.status == "queued")
                ).all()
                document_jobs = [job.id for job in queued]
            if not document_jobs:
                break
            for job_id in document_jobs:
                status = process_job(
                    job_id,
                    WORKSPACE,
                    engine=engine,
                    publish=lambda *_: True,
                    publish_index=lambda *_: True,
                )["status"]
                if status != "completed":
                    raise SystemExit(f"Document job {job_id} ended as {status}")
        result["timings"]["document_index_s"] = round(time.perf_counter() - started, 3)

        started = time.perf_counter()
        while True:
            with TenantSession(engine, workspace_id=WORKSPACE) as session:
                queued = session.exec(
                    select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
                ).all()
                index_jobs = [job.id for job in queued]
            if not index_jobs:
                break
            for job_id in index_jobs:
                status = process_index_job(
                    job_id, WORKSPACE, engine=engine, publish=lambda *_: True
                )["status"]
                if status != "completed":
                    raise SystemExit(f"Index job {job_id} ended as {status}")
        result["timings"]["index_version_s"] = round(time.perf_counter() - started, 3)

        with TenantSession(engine, workspace_id=WORKSPACE) as session:
            index = session.get(KnowledgeIndex, WORKSPACE)
            version = session.get(KnowledgeIndexVersion, index.active_version_id)
            result["version"] = {
                "id": version.id,
                "status": version.status,
                "provider": version.provider,
                "model": version.model,
                "model_revision": version.model_revision,
                "artifact_revision": version.artifact_revision,
                "dimensions": version.dimensions,
                "documents": version.document_count,
                "chunks": version.chunk_count,
                "tokens": version.token_count,
            }
            snapshot = {
                "schema": 2,
                "knowledge_index_version_id": version.id,
                "embedding": current_embedding_identity().as_dict(),
            }
            with execution_config(snapshot):
                for query, expected in QUERIES:
                    started = time.perf_counter()
                    response = search_knowledge(session, query, top_k=3)
                    elapsed = round((time.perf_counter() - started) * 1000, 2)
                    top = response.results[0] if response.results else None
                    result["retrieval"].append(
                        {
                            "query": query,
                            "expected": expected,
                            "top": top.document_id if top else None,
                            "score": top.score if top else None,
                            "pinned_version": response.knowledge_index_version_id,
                            "latency_ms": elapsed,
                            "passed": bool(top and top.document_id == expected),
                        }
                    )
        result["memory"]["rss_after_index_mb"] = rss_mb()
        engine.dispose()

    payload = json.dumps(result, ensure_ascii=False, indent=2)
    print(payload)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
    passed = (
        all(item["passed"] for item in result["retrieval"])
        and result["version"]["status"] == "ready"
        and result["vector_dimensions"] == 768
        and abs(result["vector_norm"] - 1.0) < 1e-3
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
