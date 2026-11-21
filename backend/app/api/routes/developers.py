"""Generated reference for the supported Developer API.

``GET /api/v1/openapi.json`` is built from the live application schema so it
can never drift from the installed routes, then filtered down to the
operations a developer key may call. Internal worker callbacks, carrier
(Twilio/Telnyx) callbacks, WebSocket runtime routes, and public/embed routes
are omitted.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.scopes import ANY_KEY, DEFAULT_PRESET, PRESETS, ROUTES

router = APIRouter(tags=["developers"])

_INFO = {
    "title": "OneOne Labs Developer API",
    "version": "1.0.0",
    "description": (
        "The supported subset of the OneOne Labs HTTP API for scoped developer "
        "keys. Authenticate with `Authorization: Bearer oneone_sk_...`. Each "
        "operation lists the scope it requires (`x-oneone-scope`). Operations "
        "that are not listed are not part of the developer surface and are "
        "refused for scoped keys."
    ),
}


def build_developer_openapi(app) -> dict:  # type: ignore[no-untyped-def]
    schema = app.openapi()
    source_paths = schema.get("paths", {})
    prefix = get_settings().api_prefix.rstrip("/")
    paths: dict[str, dict] = {}
    for (method, template), scope in ROUTES.items():
        full_template = f"{prefix}{template}"
        operation = source_paths.get(full_template, {}).get(method.lower())
        if not operation:
            continue
        annotated = dict(operation)
        if scope == ANY_KEY:
            annotated["x-oneone-any-key"] = True
        else:
            annotated["x-oneone-scope"] = scope
        paths.setdefault(full_template, {})[method.lower()] = annotated

    return {
        "openapi": schema.get("openapi", "3.1.0"),
        "info": {**schema.get("info", {}), **_INFO},
        "servers": schema.get("servers", []),
        "paths": dict(sorted(paths.items())),
        "components": schema.get("components", {}),
        "x-oneone-default-preset": DEFAULT_PRESET,
        "x-oneone-presets": {
            preset.id: {"scopes": list(preset.scopes), "ttl_days": preset.ttl_days}
            for preset in PRESETS.values()
        },
    }


@router.get("/openapi.json", include_in_schema=False)
def developer_openapi(request: Request) -> JSONResponse:
    return JSONResponse(build_developer_openapi(request.app))
