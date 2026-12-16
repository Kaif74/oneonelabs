from fastapi import APIRouter

from app import provider_connections, publication
from app.api.routes import (
    agents,
    analytics,
    auth,
    campaigns,
    carrier_accounts,
    channels,
    conversations,
    data,
    developers,
    end_users,
    guardrails,
    installation,
    integrations,
    issues,
    knowledge,
    license,
    meta,
    procedures,
    public,
    recordings,
    replay,
    runtime,
    telephony,
    tests,
    tools,
    versions,
    voices,
    webhooks,
    workflow,
)

api_router = APIRouter()
api_router.include_router(provider_connections.router)
api_router.include_router(publication.router)
api_router.include_router(agents.router)
api_router.include_router(analytics.router)
api_router.include_router(auth.router)
api_router.include_router(campaigns.router)
api_router.include_router(carrier_accounts.router)
api_router.include_router(channels.router)
api_router.include_router(conversations.router)
api_router.include_router(data.router)
api_router.include_router(developers.router)
api_router.include_router(end_users.router)
api_router.include_router(guardrails.router)
api_router.include_router(installation.router)
api_router.include_router(integrations.router)
api_router.include_router(issues.router)
api_router.include_router(knowledge.router)
api_router.include_router(license.router)
api_router.include_router(procedures.router)
api_router.include_router(public.router)
api_router.include_router(recordings.router)
api_router.include_router(replay.router)
api_router.include_router(runtime.router)
api_router.include_router(telephony.router)
api_router.include_router(tests.router)
api_router.include_router(tools.router)
api_router.include_router(versions.router)
api_router.include_router(voices.router)
api_router.include_router(webhooks.router)
api_router.include_router(workflow.router)

meta_router = meta.router
embed_router = public.embed_router
