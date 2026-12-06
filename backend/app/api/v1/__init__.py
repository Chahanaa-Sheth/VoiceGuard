from fastapi import APIRouter

from app.api.v1 import calls, evaluations, events

router = APIRouter()
router.include_router(events.router)
router.include_router(calls.router)
router.include_router(evaluations.router)
