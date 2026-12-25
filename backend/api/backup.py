from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, verify_csrf
from database.models import SearchFilter, User
from database.session import get_db
from filters.schemas import FilterCreate

router = APIRouter(prefix="/api/backup", tags=["backup"])


class BackupPayload(BaseModel):
    exported_at: str
    filters: list[FilterCreate]


@router.get("/export", response_model=BackupPayload)
async def export_backup(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> BackupPayload:
    """Exports this user's filters as portable JSON. Deliberately excludes
    secrets (Discord token, passwords) - this is a filter backup, not a full
    credential dump."""
    result = await db.execute(select(SearchFilter).where(SearchFilter.owner_id == user.id))
    filters = [FilterCreate.model_validate(f, from_attributes=True) for f in result.scalars().all()]
    return BackupPayload(exported_at=datetime.now(timezone.utc).isoformat(), filters=filters)


@router.post("/import", response_model=list[int], dependencies=[Depends(verify_csrf)])
async def import_backup(
    payload: BackupPayload, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> list[int]:
    """Imports filters from a previously exported backup. Imported filters
    start paused (`is_active=False`) so nothing starts polling/notifying
    until you've reviewed them - flip them on from the Filters page."""
    created_ids: list[int] = []
    for filter_data in payload.filters:
        data = filter_data.model_dump()
        data["is_active"] = False
        data["autobuy_enabled"] = False  # Autobuy nie ungefragt per Import einschalten
        search_filter = SearchFilter(owner_id=user.id, **data)
        db.add(search_filter)
        await db.flush()
        created_ids.append(search_filter.id)
    return created_ids
