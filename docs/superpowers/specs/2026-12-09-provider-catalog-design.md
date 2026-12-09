# Provider catalog dropdown — design

**Date:** 2026-12-09
**Status:** Approved

## Intent

Replace the three-option “Provider type” select in Settings → AI connections with a dropdown of
every provider this deployment allows, plus a “Custom provider” option. Connecting a provider should
be selecting it, not typing an endpoint. The backend stays the source of truth so the UI cannot offer
a host the server will reject.

## Goals

- A backend catalog lists connectable providers with label, kind, endpoint and model hints.
- Selecting a provider prefills `kind` and `endpoint`; the model stays free-text with suggestions.
- “Custom provider” is offered only when the deployment allows any public host.
- Groq and Deepgram keep their existing live “Load models” flow; other providers use hints.
- The catalog reflects `ONEONE_PROVIDER_ALLOWED_HOSTS` and `ONEONE_PROVIDER_ALLOW_ANY_HOST`.

## Non-goals

- Live `/models` discovery for arbitrary providers.
- Changing credential storage, endpoint validation, or the any-host flag semantics.
- Non-OpenAI-compatible APIs. The runtime speaks `POST {base}/chat/completions` with a Bearer key,
  so catalog LLM entries are OpenAI-compatible base URLs; Deepgram is the speech entry.

## Approaches considered

1. **Backend catalog + model hints — chosen.** One registry on the server; the UI fetches it, so the
   dropdown and the allowlist cannot drift. Model selection stays free-text with hints, with the
   existing live catalog for Groq/Deepgram. Small, safe, matches the product need.
2. **Backend catalog + live models for every provider — deferred.** More complete, but providers vary
   in auth, pagination and response shape, and a failed discovery would block adding a provider.
3. **Frontend-only preset list — rejected.** Fastest, but it duplicates the allowlist, can drift, and
   cannot reflect the any-host flag.

## Design

### Backend

- New `backend/app/provider_catalog.py`:
  - `KnownProvider` entries: `id`, `label`, `kind` (`llm` | `speech`), `endpoint`, `host`,
    `models` (a few hints), optional `docs_url`.
  - Registry of OpenAI-compatible LLM providers plus Deepgram.
- New `GET /provider-connections/catalog` in the existing router:
  - Response: `{ "providers": [...], "allow_custom": bool }`.
  - Filter to hosts in `settings.provider_allowed_hosts`.
  - `allow_custom` mirrors `settings.provider_allow_any_host`.
  - Same read authorization as listing connections.
- No schema or migration changes.

### Frontend

- `src/lib/provider-client.ts`: `ProviderCatalogEntry`, `ProviderCatalog`, `getProviderCatalog()`.
- `src/components/settings/provider-settings.tsx`:
  - Load the catalog on mount (alongside connections).
  - The “Provider type” select lists catalog entries grouped/labelled by kind, plus “Custom provider”
    only when `allow_custom`.
  - Selecting an entry sets `provider`, `kind` and `endpoint`; the model input gets a `<datalist>` of
    the entry’s hints.
  - Groq/Deepgram keep “Load models”; other entries hide the endpoint field and use hints.
  - Custom keeps the existing endpoint + free-text model fields.
  - Existing create/test/rotate/agent-assignment flows are unchanged.

### Tests

- Backend pytest for the catalog endpoint: shape, allowlist filtering, and `allow_custom` both ways.
- `npx tsc --noEmit` and a production build.
- Manual smoke in the preview UI (add a catalog provider and a custom provider).

## What is left to the builder

- Exact provider metadata (labels, endpoint paths, model hints).
- Final copy and spacing in the settings card.