"""Dashboard endpoints for Vinted accounts (linked per Discord user via /setup)
and autobuy settings. Tokens are never returned by any endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.auth.deps import get_current_user, require_admin, verify_csrf
from config.runtime import get_override, set_override
from database.models import PurchaseAttempt, User
from database.session import session_scope
from scraper.buyer import DEFAULT_DAILY_LIMIT

router = APIRouter(prefix="/api/vinted", tags=["vinted"])


class BuySettings(BaseModel):
    allowed_discord_user_ids: str = Field(default="", max_length=1000)
    daily_limit: int = Field(default=DEFAULT_DAILY_LIMIT, ge=0, le=100)


def _buyer(request: Request):
    buyer = getattr(request.app.state, "buyer", None)
    if buyer is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Backend startet noch")
    return buyer


async def _buy_settings() -> BuySettings:
    raw_limit = await get_override("autobuy_daily_limit")
    return BuySettings(
        allowed_discord_user_ids=(await get_override("buy_allowed_discord_user_ids")) or "",
        daily_limit=int(raw_limit) if raw_limit not in (None, "") else DEFAULT_DAILY_LIMIT,
    )


@router.get("/accounts")
async def list_accounts(request: Request, _user: User = Depends(get_current_user)) -> dict:
    buyer = _buyer(request)
    return {"accounts": await buyer.registry.list_links(), "buy_settings": (await _buy_settings()).model_dump()}


@router.delete("/accounts/{discord_user_id}", dependencies=[Depends(verify_csrf)])
async def unlink_account(discord_user_id: str, request: Request, _admin: User = Depends(require_admin)) -> dict:
    buyer = _buyer(request)
    await buyer.registry.unlink(discord_user_id)
    return await list_accounts(request, _admin)


@router.put("/buy-settings", dependencies=[Depends(verify_csrf)])
async def update_buy_settings(payload: BuySettings, _admin: User = Depends(require_admin)) -> BuySettings:
    ids = ",".join(x.strip() for x in payload.allowed_discord_user_ids.replace(";", ",").split(",") if x.strip())
    if any(not x.isdigit() for x in ids.split(",") if x):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Discord-IDs bestehen nur aus Ziffern (kommagetrennt).")
    await set_override("buy_allowed_discord_user_ids", ids)
    await set_override("autobuy_daily_limit", str(payload.daily_limit))
    return await _buy_settings()


@router.get("/purchases")
async def list_purchases(_user: User = Depends(get_current_user)) -> list[dict]:
    async with session_scope() as db:
        result = await db.execute(select(PurchaseAttempt).order_by(PurchaseAttempt.id.desc()).limit(50))
        rows = result.scalars().all()
    return [
        {
            "id": r.id, "vinted_item_id": r.vinted_item_id, "mode": r.mode, "status": r.status,
            "price_amount": r.price_amount, "checkout_url": r.checkout_url, "error": r.error,
            "requested_by": r.requested_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
