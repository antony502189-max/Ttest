"""Explicit owned-session query using existing public eligibility/cards/TOP.

No public endpoint/activation/provider and no debit: new-message orchestration
must use quota finalize; page reads reuse an already-owned normalized session.

Pagination is live keyset, not a frozen result set. Each page rechecks current
source/public eligibility and TOP ordering in its own repeatable-read snapshot.
Signed context detects intent/filter/config/catalog/fact/prepared-proof changes,
with conservative invalidation when another resolver's proofs change or a
previous proof set is restored. Identical preparation preserves the cursor.
Direct source, user/moderation changes and clock-driven TOP changes can
alter totals/order without rejecting a cursor. Restart without a cursor to
discover rows newly eligible or moved before the seek point. No stale card is
kept merely to preserve an earlier page's total or order.
"""
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal
from math import isfinite
from typing import Literal
from uuid import UUID

from geoalchemy2 import Geometry
from geoalchemy2.functions import ST_X, ST_Y
from sqlalchemy import and_, cast, func, literal, or_, select, text

from ..core.ai_public_catalog import PUBLIC_CATALOG_OWNER_ID, PUBLIC_CATALOG_SNAPSHOT_MAX_AGE_SECONDS
from ..models import CatalogState, ExternalListingSource, Listing
from ..models.ai_query_proof import AiQueryProof
from ..schemas.ai_listing_facts import digest
from ..schemas.ai_search_intent import SearchIntent
from ..schemas.ai_search_quota import QuotaSubject
from ..schemas.listings import (
    ListingCardSearchRequest,
    ListingCardSearchResponse,
    ListingMapRequest,
    ListingMapResponse,
)
from ..services.ai_card_cursors import AICardCursors
from ..services.ai_hard_matching import HardMatchPlan, compile_hard_match
from .ai_card_values import (
    apartment_result_priority,
    current_card_values_predicate,
    is_public_catalog_intent,
    public_catalog_values_predicate,
)
from .ai_fact_pipeline import FactPipeline
from .ai_fact_population import fact_population_signature
from .ai_fact_quality import source_freshness_predicate
from .ai_query_proofs import (
    PROOF_CONTRACT_VERSION,
    current_projection_predicate,
    proof_age_predicate,
    proof_population_signature,
)
from .ai_query_settings import configure_ai_query
from .ai_search_sessions import SearchSessions, SessionError, intent_hash
from .listings import (
    _cursor_fingerprint,
    _search_filtered_cards,
    _search_filtered_map,
    apply_search_filters,
    visible_query,
)


@dataclass(frozen=True)
class VerifiedBudgetPrice:
    listing_id: str
    matched_amount: int
    matched_period: str
    display_amount: int | None
    display_period: str
    currency: str = "EUR"
    confirmation: str = "current_source_proof"


@dataclass(frozen=True)
class VerifiedMapCenter:
    listing_id: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class VerifiedCardResult:
    cards: ListingCardSearchResponse
    intent_hash: str
    reason_codes: tuple[str, ...]
    budget_prices: tuple[VerifiedBudgetPrice, ...] = ()
    map_center: VerifiedMapCenter | None = None


class SourceCoverageUnavailable(ValueError):
    pass


PublicCatalogAuthority = Literal["primary", "guest_snapshot"]


class VerifiedCardSearch:
    def __init__(self, pipeline: FactPipeline, sessions: SearchSessions, *, signing_key: bytes,
                 source_ids: tuple[UUID, ...] | None = None, public_catalog: PublicCatalogAuthority | None = None):
        if sessions.ledger.sessions is not pipeline.sessions:
            raise ValueError("query and owned sessions must share the same database session factory")
        self.pipeline, self.sessions = pipeline, sessions
        self.cursors = AICardCursors(signing_key)
        if source_ids is not None and (type(source_ids) is not tuple or not 1 <= len(source_ids) <= 100
                or any(type(value) is not UUID for value in source_ids) or len(set(source_ids)) != len(source_ids)):
            raise ValueError("explicit bounded source cohort required")
        self.source_ids = tuple(sorted(source_ids)) if source_ids is not None else None
        if public_catalog not in (None, "primary", "guest_snapshot") or (
            public_catalog is not None and pipeline.operating_policy is None
        ):
            raise ValueError("public catalog search requires configured freshness policy and authority")
        self.public_catalog = public_catalog

    def _catalog_authority(self, intent: SearchIntent) -> PublicCatalogAuthority | None:
        return self.public_catalog if is_public_catalog_intent(intent) else None

    def _base(self, payload):
        base = apply_search_filters(visible_query(), payload)
        if self.source_ids is not None:
            # Anchor membership is re-read in this transaction. All current
            # authorities still participate in proof checks; no post-page filter.
            base = base.where(Listing.id.in_(select(ExternalListingSource.canonical_listing_id).where(
                ExternalListingSource.id.in_(self.source_ids))))
        return _materialized_candidates(base)

    def _filtered(self, payload, intent: SearchIntent, compiled: HardMatchPlan):
        authority = self._catalog_authority(intent)
        if authority is not None:
            base = apply_search_filters(visible_query(), payload)
            return base.where(published_catalog_intent_predicate(self.pipeline, intent, compiled, authority))
        base = self._base(payload)
        return base.where(_verified_intent_predicate(self.pipeline, intent, compiled,
            cohort_scope=_candidate_cohorts(base, self.pipeline)))

    async def search_owned(self, subject: QuotaSubject, session_id: UUID, expected_version: int,
                           payload: ListingCardSearchRequest) -> VerifiedCardResult:
        if type(expected_version) is not int or not 0 <= expected_version <= 2_147_483_647:
            raise ValueError("bounded expected session version required")
        # Snapshot caller containers before await, including favorite IDs.
        payload = ListingCardSearchRequest.model_validate(payload.model_dump())
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            _, intent = await self.sessions._read(session, subject, session_id)
            if intent.version != expected_version:
                raise SessionError("SESSION_VERSION_CONFLICT")
            return await self._query_intent(session, subject, intent, payload)

    async def query_candidate(self, subject: QuotaSubject, current: SearchIntent, candidate: SearchIntent,
                              payload: ListingCardSearchRequest) -> VerifiedCardResult:
        if candidate.session_id != current.session_id or candidate.version != current.version + 1:
            raise SessionError("SESSION_STATE_INVALID")
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            _, owned = await self.sessions._read(session, subject, current.session_id)
            if intent_hash(owned) != intent_hash(current):
                raise SessionError("SESSION_VERSION_CONFLICT")
            self.sessions.vocabulary.validate(candidate.criteria)
            if self.pipeline.operating_policy is not None and self._catalog_authority(candidate) is None:
                # Check coverage independently of the requested constraints:
                # zero matches is meaningful only with usable source evidence.
                base = self._base(payload)
                covered = base.where(verified_coverage_predicate(self.pipeline, candidate,
                    cohort_scope=_candidate_cohorts(base, self.pipeline)))
                if not await session.scalar(select(covered.exists())):
                    raise SourceCoverageUnavailable("SOURCE_COVERAGE_UNAVAILABLE")
            return await self._query_intent(session, subject, candidate, payload)

    async def query_result(self, subject: QuotaSubject, result_ref: UUID,
                           payload: ListingCardSearchRequest) -> VerifiedCardResult:
        # Durable original intent is reloaded on replay; never apply its patch
        # again or use a later conversational intent to recreate old semantics.
        committed = await self.sessions.result(subject, result_ref)
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await self.sessions._read(session, subject, committed.intent.session_id)
            return await self._query_intent(session, subject, committed.intent, payload)

    async def suggest_budget(self, subject: QuotaSubject, result_ref: UUID) -> VerifiedCardResult | None:
        committed = await self.sessions.result(subject, result_ref)
        budget = committed.intent.criteria.budget
        if budget is None or budget.strength != "hard":
            return None
        amount = Decimal(budget.value.amount)
        ceiling = (amount + min(amount / 10, Decimal(50))).quantize(Decimal(".01"), rounding=ROUND_DOWN)
        if ceiling <= amount or len(str(ceiling)) > 16:
            return None
        higher_budget = budget.model_copy(update={"value": budget.value.model_copy(update={"amount": str(ceiling)})})
        higher_intent = committed.intent.model_copy(update={
            "criteria": committed.intent.criteria.model_copy(update={"budget": higher_budget}),
        })
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await self.sessions._read(session, subject, committed.intent.session_id)
            exact = await self._query_intent(session, subject, committed.intent, ListingCardSearchRequest(limit=1))
            if exact.cards.total:
                return None
            nearby = await self._query_intent(session, subject, higher_intent, ListingCardSearchRequest(limit=3, sort="price_asc"))
            if not nearby.cards.items:
                return None
            cards = nearby.cards.model_copy(update={"nextCursor": None, "previousCursor": None})
            return replace(nearby, cards=cards, intent_hash=committed.intent_hash)

    async def _query_intent(self, session, subject: QuotaSubject, intent: SearchIntent,
                            payload: ListingCardSearchRequest) -> VerifiedCardResult:
        await configure_ai_query(session)
        payload = ListingCardSearchRequest.model_validate(payload.model_dump())
        compiled = compile_hard_match(intent, self.pipeline.vocabulary)
        normalized_hash = intent_hash(intent)
        catalog = await session.scalar(select(CatalogState.version).where(CatalogState.id == 1))
        authority = self._catalog_authority(intent)
        if authority is None:
            facts = await session.scalar(select(fact_population_signature()))
            if facts is None:
                raise RuntimeError("fact-catalog population state is missing")
            proofs = await session.scalar(select(proof_population_signature(
                resolver_version=self.pipeline.resolver_version, vocabulary_hash=self.pipeline.vocabulary_hash)))
            if proofs is None:
                raise RuntimeError("prepared-proof population state is missing")
            evidence_context = {"facts": facts, "proofs": proofs, "resolver": self.pipeline.resolver_version,
                "vocabulary": self.pipeline.vocabulary_hash, "proof_contract": PROOF_CONTRACT_VERSION,
                **({"source_cohort": [str(value) for value in self.source_ids]} if self.source_ids is not None else {})}
        else:
            evidence_context = {"public_catalog": authority}
        context = digest({"subject": [subject.kind, str(subject.id)], "intent": normalized_hash,
            "filters": _cursor_fingerprint(payload), "catalog": catalog, **evidence_context})
        raw_cursor = self.cursors.decode(payload.cursor, context)
        payload = payload.model_copy(update={"cursor": raw_cursor})
        # EXISTS preserves one catalog row per listing and the existing
        # commercial ordering/gallery/redirect pipeline. No post-page filter.
        filtered = self._filtered(payload, intent, compiled)
        cards = await _search_filtered_cards(session, payload, filtered, _cursor_fingerprint(payload),
            priority=apartment_result_priority(intent))
        cards = cards.model_copy(update={"nextCursor": self.cursors.encode(cards.nextCursor, context),
                                         "previousCursor": self.cursors.encode(cards.previousCursor, context)})
        budget_prices: tuple[VerifiedBudgetPrice, ...] = ()
        budget = intent.criteria.budget
        if budget and budget.strength == "hard" and cards.items:
            # Same repeatable-read snapshot and already verified card IDs.
            # Preserve native card/TOP prices while exposing the actual amount
            # confirmed in the requested period, without unit conversion.
            amount = {"monthly": Listing.monthly_price, "nightly": Listing.nightly_price,
                      "weekly": Listing.weekly_price}[budget.value.period]
            values = dict((await session.execute(select(Listing.id, amount).where(
                Listing.id.in_([UUID(card.id) for card in cards.items])))).all())
            budget_prices = tuple(VerifiedBudgetPrice(card.id, values[UUID(card.id)], budget.value.period,
                card.price, "nightly" if card.rentalMode == "holiday" else "monthly") for card in cards.items)
        # Camera metadata uses only public approximate geometry from an already
        # verified page, inside this same read-only repeatable-read snapshot.
        # Never call the side-effecting public detail/view-accounting endpoint.
        map_center = None
        if cards.items:
            location = cast(Listing.location, Geometry("POINT", srid=4326))
            positions = {str(row[0]): (row[1], row[2]) for row in (await session.execute(
                select(Listing.id, ST_Y(location), ST_X(location)).where(
                    Listing.id.in_([UUID(card.id) for card in cards.items])))).all()}
            for card in cards.items:
                latitude, longitude = positions[card.id]
                if latitude is not None and longitude is not None and isfinite(latitude) and isfinite(longitude) and abs(latitude) <= 85 and abs(longitude) <= 180:
                    map_center = VerifiedMapCenter(card.id, latitude, longitude)
                    break
        return VerifiedCardResult(cards, normalized_hash, tuple(group.name for group in compiled.criteria), budget_prices, map_center)


    async def map_owned(self, subject: QuotaSubject, session_id: UUID, expected_version: int,
                        payload: ListingMapRequest) -> "VerifiedMapResult":
        if type(expected_version) is not int or not 0 <= expected_version <= 2_147_483_647:
            raise ValueError("bounded expected session version required")
        payload = ListingMapRequest.model_validate(payload.model_dump())
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            _, intent = await self.sessions._read(session, subject, session_id)
            if intent.version != expected_version:
                raise SessionError("SESSION_VERSION_CONFLICT")
            return await self._map_intent(session, intent, payload)

    async def map_result(self, subject: QuotaSubject, result_ref: UUID,
                         payload: ListingMapRequest) -> "VerifiedMapResult":
        payload = ListingMapRequest.model_validate(payload.model_dump())
        committed = await self.sessions.result(subject, result_ref)
        async with self.pipeline.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            await self.sessions._read(session, subject, committed.intent.session_id)
            return await self._map_intent(session, committed.intent, payload)

    async def _map_intent(self, session, intent: SearchIntent, payload: ListingMapRequest) -> "VerifiedMapResult":
        await configure_ai_query(session)
        bounded = payload.model_copy(update={"minLatitude": payload.south, "maxLatitude": payload.north,
                                             "minLongitude": payload.west, "maxLongitude": payload.east})
        filtered = self._filtered(bounded, intent, compile_hard_match(intent, self.pipeline.vocabulary))
        return VerifiedMapResult(await _search_filtered_map(session, payload, filtered), intent_hash(intent))


@dataclass(frozen=True)
class VerifiedMapResult:
    map: ListingMapResponse
    intent_hash: str


def verified_intent_predicate(pipeline: FactPipeline, intent: SearchIntent, *, cohort_scope=None):
    """Identical evidence/current card-value contract for cards, map and later saved matching."""
    return _verified_intent_predicate(pipeline, intent, compile_hard_match(intent, pipeline.vocabulary), cohort_scope=cohort_scope)


def verified_coverage_predicate(pipeline: FactPipeline, intent: SearchIntent, *, cohort_scope=None):
    """Known facts for every hard requirement; values may explicitly disagree.

    Unknown/conditional/legacy/missing facts cannot turn into a meaningful
    zero-match success and debit. Current proofs and freshness remain required.
    """
    plan = compile_hard_match(intent, pipeline.vocabulary)
    conditions = [current_projection_predicate(Listing.id, resolver_version=pipeline.resolver_version,
        vocabulary_hash=pipeline.vocabulary_hash, match_plan=plan, cohort_scope=cohort_scope, coverage=True)]
    if pipeline.operating_policy is not None:
        conditions.extend((source_freshness_predicate(Listing.__table__.c.id, plan, pipeline.operating_policy),
                           proof_age_predicate(Listing.id)))
    return and_(*conditions)


def published_catalog_intent_predicate(pipeline: FactPipeline, intent: SearchIntent, plan: HardMatchPlan,
                                       authority: PublicCatalogAuthority):
    """Current structured listing fields, behind the caller's existing public visibility query."""
    policy = pipeline.operating_policy
    if policy is None or not is_public_catalog_intent(intent):
        raise ValueError("unsupported public catalog criteria or freshness policy")
    current_source = source_freshness_predicate(Listing.__table__.c.id, plan, policy)
    eligible = public_catalog_values_predicate(intent)
    if authority == "guest_snapshot":
        # The isolated mirror copies only active imports that passed the primary
        # freshness check. The observed timestamp still expires between refreshes.
        now = func.statement_timestamp()
        current_source = or_(current_source, and_(Listing.owner_user_id == PUBLIC_CATALOG_OWNER_ID,
                    Listing.last_synced_at <= now, Listing.last_synced_at >= now - literal(policy.max_age(plan))))
        snapshot_age = literal(timedelta(seconds=PUBLIC_CATALOG_SNAPSHOT_MAX_AGE_SECONDS))
        eligible = and_(eligible, or_(Listing.owner_user_id != PUBLIC_CATALOG_OWNER_ID,
            and_(Listing.updated_at <= now, Listing.updated_at >= now - snapshot_age)))
    return and_(eligible, or_(Listing.is_external.is_(False), current_source))


def _materialized_candidates(base):
    # Both the card/map query and its cohort scope need this exact public and
    # manually filtered population. Share only candidate IDs within the SQL
    # statement, rather than planning and executing eligibility twice. Live
    # proof, current values and source freshness still run before count/LIMIT;
    # this is not a cache and cannot survive the statement's snapshot.
    candidates = base.with_only_columns(Listing.id, maintain_column_froms=True).order_by(None).correlate(None)
    # Keep this role distinct from the matching-cohort CTE during ORM cloning.
    eligible = candidates.cte("ai_candidate_ids").prefix_with("MATERIALIZED")
    # Card rendering later replaces selected columns and still relies on the
    # original User/room-detail joins. Retain those FROMs, including optional
    # room details; dropping them silently creates a Cartesian product when
    # the renderer selects roomCapacity, even if the ID count is correct.
    return select(Listing).select_from(*base.get_final_froms()).where(Listing.id.in_(select(eligible.c.id)))


def _candidate_cohorts(base, pipeline):
    candidates = base.with_only_columns(Listing.id, maintain_column_froms=True).order_by(None).correlate(None)
    return select(AiQueryProof.match_cohort_id).where(AiQueryProof.canonical_listing_id.in_(candidates),
        AiQueryProof.input_status == "current", AiQueryProof.resolver_version == pipeline.resolver_version,
        AiQueryProof.vocabulary_hash == pipeline.vocabulary_hash, AiQueryProof.match_cohort_id.is_not(None)).distinct().correlate(None)


def _verified_intent_predicate(pipeline: FactPipeline, intent: SearchIntent, compiled: HardMatchPlan, *, cohort_scope=None):
    # Cards reuse this exact plan for reason codes; map compiles once above.
    facts = current_projection_predicate(Listing.id, resolver_version=pipeline.resolver_version,
        vocabulary_hash=pipeline.vocabulary_hash, match_plan=compiled, cohort_scope=cohort_scope)
    conditions = [facts, current_card_values_predicate(intent)]
    if pipeline.operating_policy is not None:
        conditions.append(source_freshness_predicate(Listing.__table__.c.id, compiled, pipeline.operating_policy))
        conditions.append(proof_age_predicate(Listing.id))
    return and_(*conditions)
