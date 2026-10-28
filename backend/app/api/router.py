from fastapi import APIRouter

from app.api.routes import (
    agents,
    analytics,
    auth,
    campaigns,
    channels,
    conversations,
    knowledge,
    meta,
    runtime,
    telephony,
    tests,
    tools,
    webhooks,
)

api_router = APIRouter()
api_router.include_router(agents.router)
api_router.include_router(analytics.router)
api_router.include_router(auth.router)
api_router.include_router(campaigns.router)
api_router.include_router(channels.router)
api_router.include_router(conversations.router)
api_router.include_router(knowledge.router)
api_router.include_router(runtime.router)
api_router.include_router(telephony.router)
api_router.include_router(tests.router)
api_router.include_router(tools.router)
api_router.include_router(webhooks.router)

meta_router = meta.router
