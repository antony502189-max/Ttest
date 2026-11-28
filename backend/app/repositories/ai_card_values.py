"""Keep verified economic criteria consistent with actual current card values.

Never use legacy boolean/capacity defaults as evidence. Price/mode displayed by
existing cards must also respect corresponding hard requirements, without unit
conversion. Missing price is not a verified budget match.
"""
from decimal import Decimal

from sqlalchemy import and_, case, func, or_, select, true
from sqlalchemy.sql.elements import ColumnElement

from ..models import Listing, User
from ..rental_classification import ONE_BEDROOM, ROOM, ROOM_TYPES, SHARED_ROOM, STUDIO
from ..schemas.ai_search_intent import SearchIntent
from ..spain_islands import ISLAND_MUNICIPALITIES
from ..spain_provinces import province_code_expression
from .listings import municipality_filter

PUBLIC_CATALOG_FIELDS = frozenset({"rental_mode", "budget", "geography", "accommodation"})
PUBLIC_ROOM_TYPES = {
    "room": {ROOM},
    "shared_room": {SHARED_ROOM},
    "studio": {STUDIO},
    "one_bedroom": {ONE_BEDROOM},
    "apartment": {ONE_BEDROOM, STUDIO},
}


def source_owner_eligible():
    # Minimal offline fixture anchors may have no owner. Real listings have a
    # non-null FK and still pass the existing stricter public visible_query.
    owner = select(1).where(User.id == Listing.owner_user_id, User.deleted_at.is_(None),
        User.blocked.is_(False)).correlate_except(User).exists()
    return or_(Listing.owner_user_id.is_(None), owner)


def current_card_values_predicate(intent: SearchIntent, *, columns=None):
    columns = Listing.__table__.c if columns is None else columns
    criteria = intent.criteria
    conditions: list[ColumnElement[bool]] = [true()]
    if criteria.rental_mode and criteria.rental_mode.strength == "hard":
        conditions.append(columns.rental_mode == criteria.rental_mode.value)
    if criteria.budget and criteria.budget.strength == "hard":
        budget = criteria.budget.value
        price = {"monthly": columns.monthly_price, "nightly": columns.nightly_price,
                 "weekly": columns.weekly_price}[budget.period]
        conditions.extend((price.is_not(None), price >= 0, price <= Decimal(budget.amount),
            columns.source_price_is_from.is_not(True), or_(columns.source_price_currency.is_(None),
                func.upper(func.trim(columns.source_price_currency)).in_(["EUR", "\u20ac"]))))
    return and_(*conditions)


def is_public_catalog_intent(intent: SearchIntent) -> bool:
    hard = {name for name in type(intent.criteria).model_fields
            if (criterion := getattr(intent.criteria, name)) is not None and criterion.strength == "hard"}
    geography, accommodation = intent.criteria.geography, intent.criteria.accommodation
    if not hard or not hard <= PUBLIC_CATALOG_FIELDS:
        return False
    if geography and geography.strength == "hard" and geography.value.zone_id is not None:
        return False
    return not (accommodation and accommodation.strength == "hard" and accommodation.value.kind == "catalog_other")


def public_catalog_values_predicate(intent: SearchIntent):
    """Match basic criteria against current published fields, without inventing optional facts."""
    criteria = intent.criteria
    predicates = [current_card_values_predicate(intent)]
    if criteria.geography and criteria.geography.strength == "hard":
        place = criteria.geography.value
        if place.municipality_code:
            predicates.append(municipality_filter((place.municipality_code,)))
        elif place.island:
            predicates.append(municipality_filter(ISLAND_MUNICIPALITIES[place.island]))
        else:
            predicates.append(province_code_expression() == place.province_code)
    if criteria.accommodation and criteria.accommodation.strength == "hard":
        property_type = criteria.accommodation.value
        kinds = property_type.alternatives or (property_type.kind,)
        categories = sorted(set().union(*(PUBLIC_ROOM_TYPES[kind] for kind in kinds)))
        predicates.append(Listing.room_type.in_(categories))
    return and_(*predicates)


def apartment_result_priority(intent: SearchIntent):
    accommodation = intent.criteria.accommodation
    if (accommodation and accommodation.strength == "hard"
            and accommodation.value.alternatives == ("apartment", "room", "shared_room")):
        return case((Listing.room_type.in_(sorted(ROOM_TYPES)), 1), else_=0)
    return None
