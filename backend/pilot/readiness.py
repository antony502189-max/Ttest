"""Read-only standing eligibility before paid IO, independent of user budget."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text

from app.core.ai_public_catalog import PUBLIC_CATALOG_OWNER_ID, PUBLIC_CATALOG_SNAPSHOT_MAX_AGE_SECONDS
from app.models import Listing
from app.repositories.ai_card_values import is_public_catalog_intent
from app.repositories.ai_verified_cards import (
    SourceCoverageUnavailable,
    verified_coverage_predicate,
    verified_intent_predicate,
)
from app.repositories.listings import visible_query
from app.schemas.ai_search_intent import SearchIntent


def readiness_query(pipeline):
    intent = SearchIntent.model_validate_json('{"schema_version":"ai-search.v1","taxonomy_version":"rental.v1",'
        '"session_id":"' + str(UUID(int=1)) + '","version":0,"criteria":{"rental_mode":{"strength":"hard","value":"long"},'
        '"budget":{"strength":"hard","value":{"amount":"1000","currency":"EUR","period":"monthly"}}}}')
    mirror_current = and_(Listing.owner_user_id == PUBLIC_CATALOG_OWNER_ID,
        Listing.updated_at >= func.statement_timestamp() - timedelta(seconds=PUBLIC_CATALOG_SNAPSHOT_MAX_AGE_SECONDS))
    return select(visible_query().where(or_(mirror_current, verified_intent_predicate(pipeline, intent))).exists())


class CatalogReadiness:
    def __init__(self, pipeline, health=None):
        self.pipeline, self.health = pipeline, health

    async def require_intent(self, intent):
        token = self.health.ticket() if self.health is not None else None
        known = is_public_catalog_intent(intent)
        if not known:
            async with self.pipeline.sessions() as session, session.begin():
                await session.execute(text("SET TRANSACTION READ ONLY"))
                known = bool(await session.scalar(select(visible_query().where(
                    verified_coverage_predicate(self.pipeline, intent)).exists())))
        if self.health is not None:
            self.health.unchanged(token)
        if not known:
            raise SourceCoverageUnavailable("SOURCE_COVERAGE_UNAVAILABLE")

    async def __call__(self):
        try:
            token=self.health.ticket() if self.health is not None else None
        except (ValueError,TypeError,OSError):
            return {'catalog_ready':False,'catalog_reason':'PILOT_CATALOG_REFRESH_UNAVAILABLE'}
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION READ ONLY"))
            ready = bool(await session.scalar(readiness_query(self.pipeline)))
        if self.health is not None:
            try:self.health.unchanged(token)
            except (ValueError,TypeError,OSError):ready=False
        return {"catalog_ready": ready, "catalog_reason": None if ready else "PILOT_CATALOG_STALE"}
