from fastapi import APIRouter

from app.api.routes import agents, conversations, meta

api_router = APIRouter()
api_router.include_router(agents.router)
api_router.include_router(conversations.router)

meta_router = meta.router
