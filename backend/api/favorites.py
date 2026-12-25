from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user, verify_csrf
from backend.schemas import FavoriteListingRead
from database.models import FavoriteListing, Listing, User
from database.session import get_db

router = APIRouter(prefix="/api/favorites", tags=["favorites"])


@router.get("", response_model=list[FavoriteListingRead])
async def list_favorites(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)) -> list[dict]:
    result = await db.execute(
        select(Listing, FavoriteListing.created_at)
        .join(FavoriteListing, FavoriteListing.listing_id == Listing.id)
        .where(FavoriteListing.user_id == user.id)
        .order_by(FavoriteListing.created_at.desc())
    )
    return [
        FavoriteListingRead(
            id=listing.id, title=listing.title, url=listing.url, price_amount=listing.price_amount,
            price_currency=listing.price_currency, brand=listing.brand, image_urls=listing.image_urls,
            created_at=created_at,
        )
        for listing, created_at in result.all()
    ]


@router.post("/{listing_id}", status_code=status.HTTP_201_CREATED, dependencies=[Depends(verify_csrf)])
async def add_favorite(
    listing_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> dict:
    listing = await db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Inserat nicht gefunden")
    existing = await db.execute(
        select(FavoriteListing.id).where(FavoriteListing.user_id == user.id, FavoriteListing.listing_id == listing_id)
    )
    if existing.scalar_one_or_none() is None:
        db.add(FavoriteListing(user_id=user.id, listing_id=listing_id))
    return {"ok": True}


@router.delete("/{listing_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(verify_csrf)])
async def remove_favorite(
    listing_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> None:
    result = await db.execute(
        select(FavoriteListing).where(FavoriteListing.user_id == user.id, FavoriteListing.listing_id == listing_id)
    )
    favorite = result.scalar_one_or_none()
    if favorite:
        await db.delete(favorite)
