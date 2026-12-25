from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, verify_csrf
from database.models import Notification, SearchFilter, User
from database.session import get_db
from filters.schemas import FilterCreate, FilterRead, FilterUpdate
from filters.vinted_url import country_from_url
from scraper.poller import PollerService

router = APIRouter(prefix="/api/filters", tags=["filters"])


def get_poller(request: Request) -> PollerService:
    return request.app.state.poller


_CRITERIA_FIELDS = ("source_url", "keywords", "brands", "categories", "sizes", "conditions", "colors", "materials")


def _require_criteria(obj: object) -> None:
    """A filter without any criteria matches *every* new listing on Vinted
    and would flood the Discord channel - refuse it."""
    has_text = any(getattr(obj, f, None) for f in _CRITERIA_FIELDS)
    has_price = getattr(obj, "price_max", None) is not None
    if not (has_text or has_price):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Filter braucht mindestens ein Kriterium (Vinted-Link, Schlagwort, Marke, Kategorie, Größe ... "
            "oder Höchstpreis) - sonst wird jeder neue Artikel auf Vinted gemeldet.",
        )
    if getattr(obj, "autobuy_enabled", False):
        if getattr(obj, "autobuy_max_price", None) is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Für Autobuy bitte einen Autobuy-Höchstpreis eintragen.")
        uid = (getattr(obj, "autobuy_discord_user_id", "") or "").strip()
        if not uid.isdigit():
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Für Autobuy die Discord-ID eintragen, deren Vinted-Konto (/setup) kauft und die DM bekommt.",
            )


@router.get("", response_model=list[FilterRead])
async def list_filters(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> list[SearchFilter]:
    result = await db.execute(select(SearchFilter).where(SearchFilter.owner_id == user.id).order_by(SearchFilter.id))
    return list(result.scalars().all())


@router.post("", response_model=FilterRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(verify_csrf)])
async def create_filter(
    payload: FilterCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    poller: PollerService = Depends(get_poller),
) -> SearchFilter:
    data = payload.model_dump()
    if data["source_url"]:
        data["country"] = country_from_url(data["source_url"]) or data["country"]
    search_filter = SearchFilter(owner_id=user.id, **data)
    _require_criteria(search_filter)
    db.add(search_filter)
    await db.flush()
    if search_filter.is_active:
        # Scheduled as a background task (runs strictly after the response
        # is sent, which is strictly after get_db()'s commit) rather than
        # awaited here - starting the poller immediately would let its
        # background query race the still-open transaction on this same
        # SQLite file and collide with it.
        background_tasks.add_task(poller.start_filter, search_filter.id)
    return search_filter


async def _get_owned_filter(filter_id: int, db: AsyncSession, user: User) -> SearchFilter:
    search_filter = await db.get(SearchFilter, filter_id)
    if search_filter is None or search_filter.owner_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Filter nicht gefunden")
    return search_filter


@router.get("/{filter_id}", response_model=FilterRead)
async def get_filter(
    filter_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> SearchFilter:
    return await _get_owned_filter(filter_id, db, user)


@router.put("/{filter_id}", response_model=FilterRead, dependencies=[Depends(verify_csrf)])
async def update_filter(
    filter_id: int,
    payload: FilterUpdate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    poller: PollerService = Depends(get_poller),
) -> SearchFilter:
    search_filter = await _get_owned_filter(filter_id, db, user)
    was_active = search_filter.is_active

    changes = payload.model_dump(exclude_unset=True)
    if changes.get("source_url"):
        changes["country"] = country_from_url(changes["source_url"]) or changes.get("country", search_filter.country)
    for key, value in changes.items():
        setattr(search_filter, key, value)
    _require_criteria(search_filter)
    await db.flush()

    if search_filter.is_active and not was_active:
        background_tasks.add_task(poller.start_filter, search_filter.id)
    elif not search_filter.is_active and was_active:
        background_tasks.add_task(poller.stop_filter, search_filter.id)

    return search_filter


@router.patch("/{filter_id}/toggle", response_model=FilterRead, dependencies=[Depends(verify_csrf)])
async def toggle_filter(
    filter_id: int,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    poller: PollerService = Depends(get_poller),
) -> SearchFilter:
    search_filter = await _get_owned_filter(filter_id, db, user)
    search_filter.is_active = not search_filter.is_active
    await db.flush()
    if search_filter.is_active:
        background_tasks.add_task(poller.start_filter, search_filter.id)
    else:
        background_tasks.add_task(poller.stop_filter, search_filter.id)
    return search_filter


@router.post("/{filter_id}/duplicate", response_model=FilterRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(verify_csrf)])
async def duplicate_filter(
    filter_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> SearchFilter:
    original = await _get_owned_filter(filter_id, db, user)
    copy = SearchFilter(
        owner_id=user.id,
        name=f"{original.name} (Kopie)",
        brands=list(original.brands), categories=list(original.categories), sizes=list(original.sizes),
        conditions=list(original.conditions), colors=list(original.colors), materials=list(original.materials),
        keywords=list(original.keywords), excluded_keywords=list(original.excluded_keywords),
        price_min=original.price_min, price_max=original.price_max,
        country=original.country, language=original.language, shipping=original.shipping, sort=original.sort,
        discord_channel_id=original.discord_channel_id, source_url=original.source_url,
        is_active=False,  # duplicates start paused so you can tweak before it goes live
    )
    db.add(copy)
    await db.flush()
    return copy


@router.delete("/{filter_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(verify_csrf)])
async def delete_filter(
    filter_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    poller: PollerService = Depends(get_poller),
) -> None:
    search_filter = await _get_owned_filter(filter_id, db, user)
    await poller.stop_filter(filter_id)
    # Bulk SQL deletes: loading hundreds of thousands of Notification rows
    # through the ORM cascade would take minutes on a Raspberry Pi.
    await db.execute(delete(Notification).where(Notification.filter_id == filter_id))
    await db.execute(delete(SearchFilter).where(SearchFilter.id == filter_id))
    db.expunge(search_filter)
