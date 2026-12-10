# Provider Catalog Dropdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the three-option “Provider type” select with a backend-driven provider catalog dropdown plus a custom-provider option.

**Architecture:** A backend registry (`provider_catalog.py`) is filtered by the existing allowlist and exposed at `GET /provider-connections/catalog`. The settings UI fetches it, renders provider options that prefill kind/endpoint/model hints, and keeps the existing create/test/rotate flows.

**Tech Stack:** FastAPI + Pydantic + pytest; Next.js/React/TypeScript; existing `provider-client.ts` request helper.

**Spec:** `docs/superpowers/specs/2026-12-09-provider-catalog-design.md`

## Global Constraints

- The runtime only speaks OpenAI-compatible `POST {base}/chat/completions` with a Bearer key. LLM catalog entries must be OpenAI-compatible base URLs; Deepgram is the only speech entry.
- The backend remains the source of truth: the catalog reflects `provider_allowed_hosts` and `provider_allow_any_host`.
- Catalog read uses `WorkspaceSessionDep` (same as `GET /provider-connections`); create/test/rotate stay admin-only.
- No schema, migration, credential, or allowlist-semantics changes.
- Do not commit `backend/.env`. Only `.env.example` is tracked.
- Before frontend edits, read the installed Next.js guide under `node_modules/next/dist/docs/` per `AGENTS.md`.

## Review Focus

- Operator adds a host to `ONEONE_PROVIDER_ALLOWED_HOSTS` that is not in the registry: it must still appear as a generic entry, not disappear.
- `provider_allow_any_host` true: every known provider is offered and “Custom provider” is shown.
- Deepgram must be labelled `speech` and never offered as an LLM.
- A provider with an empty `models` list must not break the model input.
- If the catalog request fails, the form must still allow a custom connection (custom-only fallback), not block the card.

---

### Task 1: Backend catalog registry and endpoint

**Files:**
- Create: `backend/app/provider_catalog.py`
- Modify: `backend/app/provider_connections.py`
- Test: `backend/tests/test_provider_catalog.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) KnownProvider`: `id: str`, `label: str`, `kind: str`, `endpoint: str`, `host: str`, `models: tuple[str, ...]`, `docs_url: str | None = None`
  - `KNOWN_PROVIDERS: tuple[KnownProvider, ...]`
  - `catalog_for(settings) -> list[dict[str, object]]` returning `{id,label,kind,endpoint,models,docs_url}` dicts.
  - Pydantic `ProviderCatalogEntry`, `ProviderCatalogRead` in `provider_connections.py`.
  - `GET /provider-connections/catalog` → `{ "providers": [...], "allow_custom": bool }`.

- [ ] **Step 1: Write failing tests**

`backend/tests/test_provider_catalog.py`:

```python
from app.core.config import Settings
from app.provider_catalog import catalog_for

def test_catalog_filters_to_the_allowlist():
    settings = Settings(provider_allowed_hosts=["api.openai.com"], provider_allow_any_host=False)
    hosts = {entry["host"] for entry in catalog_for(settings)}
    assert hosts == {"api.openai.com"}

def test_unknown_allowed_host_becomes_a_generic_entry():
    settings = Settings(provider_allowed_hosts=["llm.example.com"], provider_allow_any_host=False)
    entries = catalog_for(settings)
    assert entries[0]["id"] == "llm-example-com"
    assert entries[0]["label"] == "llm.example.com"
    assert entries[0]["endpoint"] == "https://llm.example.com"
    assert entries[0]["kind"] == "llm"

def test_allow_any_host_offers_every_known_provider():
    settings = Settings(provider_allowed_hosts=[], provider_allow_any_host=True)
    ids = {entry["id"] for entry in catalog_for(settings)}
    assert {"openai", "groq", "deepgram"} <= ids
    assert next(e for e in catalog_for(settings) if e["id"] == "deepgram")["kind"] == "speech"
```

Route test (same file):

```python
def test_catalog_endpoint_shape(client, monkeypatch):
    response = client.get("/api/v1/provider-connections/catalog")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["providers"], list)
    assert isinstance(body["allow_custom"], bool)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_provider_catalog.py -q`
Expected: FAIL (`ModuleNotFoundError: app.provider_catalog`).

- [ ] **Step 3: Implement the registry**

Create `backend/app/provider_catalog.py` with the dataclass, the registry, and `catalog_for`. Registry entries (OpenAI-compatible base URLs):

`openai` → `https://api.openai.com/v1`; `anthropic` → `https://api.anthropic.com/v1`;
`gemini` → `https://generativelanguage.googleapis.com/v1beta/openai`;
`groq` → `https://api.groq.com/openai/v1`; `openrouter` → `https://openrouter.ai/api/v1`;
`deepseek` → `https://api.deepseek.com/v1`; `mistral` → `https://api.mistral.ai/v1`;
`together` → `https://api.together.xyz/v1`; `xai` → `https://api.x.ai/v1`;
`cerebras` → `https://api.cerebras.ai/v1`; `fireworks` → `https://api.fireworks.ai/inference/v1`;
`perplexity` → `https://api.perplexity.ai/orchestrator/v1`;
`sambanova` → `https://api.sambanova.ai/v1`;
`novita` → `https://api.novita.ai/v3/openai`; `hyperbolic` → `https://api.hyperbolic.xyz/v1`;
`moonshot` → `https://api.moonshot.cn/v1`; `cohere` → `https://api.cohere.ai/compatibility/v1`;
`deepgram` → `https://api.deepgram.com` (`kind="speech"`, models `("nova-3",)`).

Implementation rules:
- Include a known provider when `settings.provider_allow_any_host` or its `host` is in `settings.provider_allowed_hosts`.
- For allowed hosts with no registry entry, append `id=host.replace(".", "-")`, `label=host`, `kind="llm"`, `endpoint=f"https://{host}"`, `models=()`.
- Sort by registry order, then generic entries by host.

- [ ] **Step 4: Add the endpoint**

In `backend/app/provider_connections.py`:
- Import `catalog_for`.
- Add `ProviderCatalogEntry` / `ProviderCatalogRead` Pydantic models.
- Add the route **before** `@router.get("/{connection_id}/models")` to avoid path capture:

```python
@router.get("/catalog", response_model=ProviderCatalogRead)
def provider_catalog(session: WorkspaceSessionDep) -> ProviderCatalogRead:
    settings = get_settings()
    return ProviderCatalogRead(
        providers=[ProviderCatalogEntry(**entry) for entry in catalog_for(settings)],
        allow_custom=settings.provider_allow_any_host,
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_provider_catalog.py -q`
Expected: PASS. Then run `backend\.venv\Scripts\python.exe -m ruff check backend\app\provider_catalog.py backend\app\provider_connections.py backend\tests\test_provider_catalog.py`.

- [ ] **Step 6: Commit**

```bash
git add backend/app/provider_catalog.py backend/app/provider_connections.py backend/tests/test_provider_catalog.py
git commit -m "feat: expose a filtered provider catalog"
```

---

### Task 2: Frontend catalog client and dropdown

**Files:**
- Modify: `src/lib/provider-client.ts`
- Modify: `src/components/settings/provider-settings.tsx`

**Interfaces:**
- Consumes: `GET /provider-connections/catalog` from Task 1.
- Produces:
  - `ProviderCatalogEntry { id, label, kind: "llm" | "speech", endpoint, models: string[], docs_url: string | null }`
  - `ProviderCatalog { providers: ProviderCatalogEntry[]; allow_custom: boolean }`
  - `getProviderCatalog(): Promise<ProviderCatalog>`

- [ ] **Step 1: Add the client types and request**

In `src/lib/provider-client.ts`, add the interfaces and:

```ts
export const getProviderCatalog = () =>
  request<ProviderCatalog>(`${base}/catalog`);
```

- [ ] **Step 2: Load the catalog in the settings component**

In `provider-settings.tsx`:
- Add `catalog` state (`ProviderCatalog | null`) and load it in a `React.useEffect` on mount; on failure set `catalog` to `{ providers: [], allow_custom: true }` so custom remains usable.
- Replace `ProviderType = "custom" | "deepgram" | "groq"` with a string id (`"custom"` default).
- `selectProvider(id)` looks up the entry; sets `kind` from it (or `llm` for custom), prefills `endpoint`, clears model/voice/catalog. Custom keeps the endpoint input.
- The select renders a “Custom provider” option only when `catalog.allow_custom`, then each `catalog.providers` entry as `<label> (<kind>)`.
- For catalog entries other than Groq/Deepgram, hide the endpoint field and render the model input with a `<datalist>` of `entry.models`. Groq/Deepgram keep “Load models”.
- Guard the save button with the selected entry’s kind instead of the old `provider === "deepgram"` check.

- [ ] **Step 3: Typecheck**

Run: `npx tsc --noEmit`
Expected: exit 0.

- [ ] **Step 4: Manual smoke (after backend restart)**

Settings → AI connections: choose a catalog provider (endpoint prefilled), choose Custom (endpoint field appears), save each. Confirm a provider the allowlist lacks is not listed.

- [ ] **Step 5: Commit**

```bash
git add src/lib/provider-client.ts src/components/settings/provider-settings.tsx
git commit -m "feat(web): provider catalog dropdown with custom option"
```

---

### Task 3: Fold in existing local fixes, verify, and open the PR

**Files:**
- Include (already modified in the working tree): `backend/app/core/config.py`, `backend/app/provider_connections.py`, `backend/app/runtime_stream.py`, `.env.example`
- Include docs: `docs/superpowers/specs/2026-12-09-provider-catalog-design.md`, this plan.
- Exclude: `backend/.env`, `.voice-29-fix/`, `.voice-quality-pr/`, unrelated voice-observability docs and `pytest-voice-handoff.log`.

- [ ] **Step 1: Verify the combined backend**

Run: `backend\.venv\Scripts\python.exe -m pytest backend\tests\test_provider_catalog.py backend\tests\test_byok.py -q`
Expected: PASS.

- [ ] **Step 2: Verify frontend and build**

Run: `npx tsc --noEmit` then `npm run build`
Expected: both exit 0.

- [ ] **Step 3: Commit the any-host setting, validation and logging with the catalog work**

```bash
git add .env.example backend/app/core/config.py backend/app/provider_connections.py backend/app/runtime_stream.py docs/superpowers/specs/2026-12-09-provider-catalog-design.md docs/superpowers/plans/2026-12-09-provider-catalog.md
git commit -m "feat: allow self-hosted provider hosts and log turn failures"
```

- [ ] **Step 4: Push and open the PR**

```bash
git push -u origin feature/provider-catalog
gh pr create --base main --head feature/provider-catalog --title "Provider catalog dropdown and self-hosted provider hosts" --body "<summary, screenshots, test plan>"
```

- [ ] **Step 5: Report**

Return the branch name, commit SHAs, commands and results, and any remaining manual checks.

---

## Self-review

- **Spec coverage:** catalog endpoint (Task 1), dropdown + custom (Task 2), folding and PR (Task 3). Covered.
- **Step scan:** every test/code step names exact files, signatures, values or commands.
- **Type consistency:** `ProviderCatalogEntry`/`ProviderCatalog` names match between tasks; `catalog_for` returns dicts consumed by the route.
- **Review focus:** generic allowed hosts, allow-any, Deepgram kind, empty model lists, catalog-failure fallback each have an assertion or explicit UI behavior.
- **Proportion:** three tasks; no implementation bodies beyond the route and the exact rules.
