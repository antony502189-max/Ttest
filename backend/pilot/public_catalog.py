"""Mirror public search cards into the isolated guest database."""

from datetime import date, datetime, timedelta
from ipaddress import ip_address
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from geoalchemy2 import Geometry
from geoalchemy2.functions import ST_X, ST_Y
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import case, cast, delete, func, literal_column, or_, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ai_public_catalog import PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS, PUBLIC_CATALOG_OWNER_ID
from app.core.media_limits import MAX_LISTING_PHOTOS
from app.models import ExternalListingSource, Listing, User
from app.repositories.ai_fact_quality import source_freshness_predicate
from app.repositories.listings import image_asset_ids_subquery, point, visible_query
from app.services.ai_fact_quality import FactQualityPolicy
from app.services.ai_hard_matching import HardMatchPlan

SCHEMA = "pilot-public-catalog.v1"
MAX_RECORDS = 10_000
MIRROR_OWNER_EMAIL = "public-catalog@closed-demo.invalid"


class PublicCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    title: Annotated[str, Field(max_length=240)]
    city: Annotated[str, Field(max_length=120)]
    area: Annotated[str, Field(max_length=120)]
    province_code: Annotated[str, Field(pattern=r"^[0-9]{2}$")] | None
    rental_mode: Literal["long", "holiday"]
    monthly_price: int | None
    nightly_price: int | None
    weekly_price: int | None
    room_type: Annotated[str, Field(max_length=64)]
    bedroom_count: int | None
    current_residents: int
    room_capacity: int | None
    room_size_m2: int | None
    available_from: date | None
    bills_included: bool | None
    advertiser_type: Annotated[str, Field(max_length=32)] | None
    is_external: bool
    primary_source: Annotated[str, Field(max_length=64)] | None
    primary_source_url: str | None
    source_price_text: Annotated[str, Field(max_length=120)] | None
    source_price_currency: Annotated[str, Field(max_length=8)] | None
    source_price_period: Annotated[str, Field(max_length=16)] | None
    source_price_is_from: bool | None
    published_at: AwareDatetime
    expires_at: AwareDatetime | None
    last_synced_at: AwareDatetime | None
    latitude: Annotated[float, Field(ge=-90, le=90)] | None
    longitude: Annotated[float, Field(ge=-180, le=180)] | None
    native_image_ids: Annotated[list[UUID], Field(max_length=MAX_LISTING_PHOTOS)]
    external_image_urls: Annotated[list[str], Field(max_length=MAX_LISTING_PHOTOS)]


class PublicCatalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["pilot-public-catalog.v1"]
    records: Annotated[list[PublicCard], Field(max_length=MAX_RECORDS)]


def export_statement(excluded: tuple[UUID, ...]) -> str:
    """Reuse ordinary visibility and carry per-source freshness into the mirror."""
    policy = FactQualityPolicy(
        price_max_age_seconds=PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS,
        policy_max_age_seconds=PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS,
        evidence_retention_seconds=PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS,
    )
    fresh = source_freshness_predicate(Listing.id, HardMatchPlan(()), policy)
    source = ExternalListingSource.__table__.alias("public_catalog_source")
    last_synced_at = select(func.min(source.c.last_success_at)).where(
        source.c.canonical_listing_id == Listing.id, source.c.current_status == "active",
    ).correlate(Listing).scalar_subquery()
    location = cast(Listing.location, Geometry("POINT", srid=4326))
    image_range = f"$[0 to {MAX_LISTING_PHOTOS - 1}]"
    empty = literal_column("'[]'::jsonb")
    fields = {
        "published_at": func.coalesce(Listing.published_at, Listing.created_at),
        "primary_source_url": case((Listing.is_external.is_(True), Listing.primary_source_url)),
        "last_synced_at": last_synced_at,
        "latitude": ST_Y(location),
        "longitude": ST_X(location),
        "native_image_ids": func.coalesce(func.jsonb_path_query_array(
            func.to_jsonb(image_asset_ids_subquery()), image_range,
        ), empty),
        "external_image_urls": func.coalesce(func.jsonb_path_query_array(
            Listing.external_image_urls, image_range,
        ), empty),
    }
    columns = [fields[key].label(key) if key in fields else getattr(Listing, key) for key in PublicCard.model_fields]
    eligible = visible_query().with_only_columns(*columns).where(
        Listing.id.not_in(excluded),
        or_(Listing.expires_at.is_(None), Listing.expires_at > func.statement_timestamp()),
        or_(Listing.is_external.is_(False), fresh),
    ).order_by(Listing.id).limit(MAX_RECORDS + 1).subquery("cards")
    query = select(func.jsonb_build_object(
        "schema_version", SCHEMA,
        "records", func.coalesce(func.jsonb_agg(func.to_jsonb(eligible.table_valued())), empty),
    )).select_from(eligible)
    return str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).replace("%%", "%")


def _is_public_url(value: str | None) -> bool:
    if value is None or len(value) > 2048 or "\\" in value or any(char.isspace() for char in value):
        return False
    try:
        url = urlsplit(value)
        host = url.hostname
    except ValueError:
        return False
    if url.scheme != "https" or host is None or url.username is not None or url.password is not None:
        return False
    try:
        return ip_address(host).is_global
    except ValueError:
        name = host.rstrip(".")
        return "." in name and not name.endswith((".localhost", ".local", ".internal"))


async def reconcile(session: AsyncSession, raw: object, protected: set[UUID], captured: datetime) -> int:
    snapshot = PublicCatalog.model_validate(raw)
    ids = {card.id for card in snapshot.records}
    if ids & protected or len(ids) != len(snapshot.records):
        raise ValueError("PILOT_PUBLIC_CATALOG_IDENTITY_MISMATCH")
    oldest_source = captured - timedelta(seconds=PUBLIC_CATALOG_MAX_SOURCE_AGE_SECONDS)
    for card in snapshot.records:
        if card.is_external and (not card.last_synced_at or not oldest_source <= card.last_synced_at <= captured):
            raise ValueError("PILOT_PUBLIC_CATALOG_FRESHNESS_INVALID")
        if (card.latitude is None) != (card.longitude is None):
            raise ValueError("PILOT_PUBLIC_CATALOG_COORDINATES_INVALID")

    owner = await session.get(User, PUBLIC_CATALOG_OWNER_ID)
    if owner is None:
        session.add(User(id=PUBLIC_CATALOG_OWNER_ID, email=MIRROR_OWNER_EMAIL, name="112233.es", role="host"))
        await session.flush()
    elif owner.email != MIRROR_OWNER_EMAIL:
        raise ValueError("PILOT_PUBLIC_CATALOG_OWNER_MISMATCH")

    for start in range(0, len(snapshot.records), 250):
        rows = []
        for card in snapshot.records[start:start + 250]:
            public = card.model_dump(exclude={"latitude", "longitude", "native_image_ids", "external_image_urls"})
            if not card.is_external or not _is_public_url(card.primary_source_url):
                public["primary_source_url"] = None
            rows.append({
                **public,
                "owner_user_id": PUBLIC_CATALOG_OWNER_ID,
                "status": "published",
                "updated_at": captured,
                "approximate_address": "",
                "location": point(card.longitude, card.latitude) if card.longitude is not None and card.latitude is not None else None,
                "external_image_urls": [f"/api/v1/media/{image}" for image in card.native_image_ids]
                or [url for url in card.external_image_urls if _is_public_url(url)],
            })
        statement = insert(Listing).values(rows)
        updates = {field: statement.excluded[field] for field in rows[0] if field not in {"id", "owner_user_id"}}
        written = await session.scalars(statement.on_conflict_do_update(
            index_elements=[Listing.id], set_=updates, where=Listing.owner_user_id == PUBLIC_CATALOG_OWNER_ID,
        ).returning(Listing.id))
        if len(written.all()) != len(rows):
            raise ValueError("PILOT_PUBLIC_CATALOG_OWNER_MISMATCH")
    await session.execute(delete(Listing).where(Listing.owner_user_id == PUBLIC_CATALOG_OWNER_ID, Listing.id.not_in(ids)))
    return len(ids)


async def invalidate(session: AsyncSession) -> None:
    """A proof-only refresh must not extend the life of an older public mirror."""
    await session.execute(delete(Listing).where(Listing.owner_user_id == PUBLIC_CATALOG_OWNER_ID))
