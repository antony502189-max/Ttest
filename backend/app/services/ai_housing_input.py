"""Whole-request housing minimization into the existing typed intent contract.

Only generated schema values leave the process. Unconsumed words, ambiguous
alternatives and contradictory clauses reject the entire request before IO.
This is a conservative language boundary, not clearance for arbitrary user text.
"""
import json
import re
from decimal import Decimal

from pydantic import ValidationError

from ..schemas.ai_clarification import ClarificationReason
from ..schemas.ai_search_intent import Dates, IntentPatch, apply_patch
from ..spain_municipalities import MUNICIPALITIES, normalized_municipality, unique_municipality_aliases
from ..spain_provinces import PROVINCE_CODES
from .ai_deepseek_intent import IntentClarificationRequired, OutboundIntentInput, ProviderFailure, _criteria_state
from .ai_housing_numbers import AMOUNTS


def clarification(reason: ClarificationReason = "unsupported"):
    raise IntentClarificationRequired(reason)


def _fold(value):
    return value.casefold().replace("ё", "е").strip()


def _joined_city_codes(aliases, municipalities):
    # ASR can omit a word boundary in a proper name ("Лалагуна"). Derive
    # spellings from complete existing names only, preserving every letter.
    # Include ALL canonical cities when detecting collisions, even cities
    # excluded from the unique-alias map. Never choose between municipalities.
    candidates = {}
    for code, name in municipalities.items():
        candidates.setdefault(_fold(name).replace(" ", ""), set()).add(code)
    for alias, code in aliases.items():
        candidates.setdefault(alias.replace(" ", ""), set()).add(code)
    return {alias.replace(" ", ""): code for alias, code in aliases.items()
            if " " in alias and alias.replace(" ", "") not in aliases
            and len(candidates[alias.replace(" ", "")]) == 1}


# Reviewed local spellings only. Keep the full Santa Cruz name available in
# both geography tables so an explicit city or province retains its scope.
TENERIFE_CYRILLIC = ("тенерифе", "тенрифе", "тенерфе", "тенериф")
SANTA_CRUZ_TENERIFE = tuple(
    separator.join(("санта", "крус", "де", island))
    for separator in (" ", "-") for island in TENERIFE_CYRILLIC
)
CITY_CODES = {}
for _code in MUNICIPALITIES:
    for _alias in unique_municipality_aliases(_code):
        CITY_CODES[_alias] = _code
    if normalized_municipality(MUNICIPALITIES[_code]) in unique_municipality_aliases(_code):
        CITY_CODES[_fold(MUNICIPALITIES[_code])] = _code
CITY_CODES.update({"мадрид": "28079", "барселона": "08019", "валенсия": "46250",
                   "мадриде": "28079", "барселоне": "08019", "валенсии": "46250",
                   "адехе": "38001", "адэхе": "38001", "арона": "38006", "ароне": "38006", "аронне": "38006",
                   "ла лагуна": "38023", "ла-лагуна": "38023", "ла лагуне": "38023", "ла-лагуне": "38023"})
CITY_CODES.update(dict.fromkeys(SANTA_CRUZ_TENERIFE, "38038"))
CITY_CODES.update(_joined_city_codes(CITY_CODES, MUNICIPALITIES))
CITY_PATTERN = "|".join(re.escape(v) for v in sorted(CITY_CODES, key=len, reverse=True))
PROVINCES = {v.casefold(): k for k, v in PROVINCE_CODES.items()} | {normalized_municipality(v): k for k, v in PROVINCE_CODES.items()}
PROVINCES.update({
    "мадрид": "28", "мадриде": "28", "барселона": "08", "барселоне": "08",
    "валенсия": "46", "валенсии": "46",
})
PROVINCES.update(dict.fromkeys(SANTA_CRUZ_TENERIFE, "38"))
PROVINCE_PATTERN = "|".join(re.escape(v) for v in sorted(PROVINCES, key=len, reverse=True))
MONTHS = {}
for _names in ("january february march april may june july august september october november december",
               "января февраля марта апреля мая июня июля августа сентября октября ноября декабря",
               "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"):
    MONTHS.update({v: i for i, v in enumerate(_names.split(), 1)})
MONTH_PATTERN = "(?:" + "|".join(MONTHS) + ")"

BOOL_WORDS = {
    "furnished": ("furnished", "amueblado", "amueblada", "с мебелью", "меблированная", "меблированную", "мебели"),
    "bills_included": ("bills included", "gastos incluidos", "коммунальные включены", "с коммунальными", "коммунальные платежи включены",
                       "включенными счетами", "счета включены", "все счета включены", "коммуналка включена"),
    "balcony": ("balcony", "balcon", "balcón", "балкон", "балконом", "балкона"),
    "terrace": ("terrace", "terraza", "терраса", "террасой", "террасу", "террасы"),
}
ACCOMMODATION = {
    "shared_room": ("a shared room", "shared room", "una habitación compartida", "una habitacion compartida",
                    "habitación compartida", "habitacion compartida", "общая комната", "место в комнате"),
    "room": ("a room", "room", "rooms", "una habitación", "una habitacion", "habitación", "habitacion", "habitaciones", "комната", "комнату", "комнаты"),
    "studio": ("a studio", "studio", "un estudio", "estudio", "студия", "студию"),
    "one_bedroom": ("a 1 bedroom apartment", "a one-bedroom apartment", "1 bedroom apartment", "1-bedroom apartment",
                    "one-bedroom apartment", "piso de un dormitorio", "un piso de un dormitorio",
                    "квартира с 1 спальней", "квартиру с 1 спальней", "квартиры с 1 спальней"),
    "apartment": ("an apartment", "a flat", "apartments", "apartment", "flats", "flat",
                  "an entire apartment", "entire apartment", "entire apartments", "a whole apartment", "whole apartment",
                  "whole apartments", "an entire flat", "entire flat", "a whole flat", "whole flat", "whole flats",
                  "only an apartment", "only apartments", "only a flat", "apartment only", "flat only",
                  "only an entire apartment", "only a whole apartment", "only whole apartments", "only a whole flat",
                  "whole apartment only", "entire apartment only",
                  "un piso", "un apartamento", "pisos", "piso", "apartamentos", "apartamento",
                  "un piso entero", "piso entero", "un apartamento entero", "apartamento entero",
                  "un piso completo", "piso completo", "un apartamento completo", "apartamento completo",
                  "solo un piso", "solo un apartamento", "solo pisos", "solo apartamentos",
                  "pisos enteros", "pisos completos", "apartamentos enteros", "apartamentos completos",
                  "solo un piso entero", "solo un apartamento completo", "solo pisos enteros", "solo apartamentos completos",
                  "целая квартира", "целую квартиру", "целые квартиры",
                  "отдельная квартира", "отдельную квартиру", "отдельные квартиры", "отдельных квартир",
                  "только квартира", "только квартиру", "только квартиры", "только отдельная квартира",
                  "только отдельную квартиру", "только отдельные квартиры", "только целую квартиру", "только целая квартира",
                  "квартира целиком", "квартиру целиком", "квартира", "квартиру", "квартиры", "квартир",
                  "апартаменты", "апартаментов"),
}
# The voice model can mix lookalike letters or drop the e in Tenerife.
# Accept these forms only at the boundary of this island name.
TENERIFE = (
    r"(?:(?:on|in|en|на|в) )?(?:(?:the island of|la isla de|острове|остров) )?"
    rf"(?:[tт][eе](?:n[eе]?rif|н[eе]?риф)[eе]|{'|'.join(TENERIFE_CYRILLIC)})"
)
GENERIC_HOUSING = r"жилье|жилья|housing|accommodation|(?:a )?place to live|(?:una )?vivienda|(?:un )?alojamiento"
FOLLOWUP_PREFIX = r"теперь|а теперь|now|and now|ahora|y ahora"
SEARCH_VERB = (
    r"find(?: me)?|show(?: me)?|search for|(?:i am |i'm )?looking for|busco|buscar|estoy buscando|"
    r"(?:я )?ищу|ищем|искать|поищи(?:те)?(?: мне)?|поискать|найди(?:те)?(?: мне)?|найти|"
    r"подбери(?:те)?(?: мне)?|покажи(?:те)?(?: мне)?"
)
TRANSCRIPT_FORMATTING = str.maketrans("", "", "\u200b\u2060\ufeff")
GENERAL_PETS = (
    r"(?:(?:a|an) )?pet[- ]friendly|(?:where )?(?:pets are allowed|allows? pets|accepts? pets)|with pets"
    r"|(?:que )?(?:admit[ea]n?|acept[ea]n?) mascotas|(?:con|se admiten) mascotas"
    r"|(?:(?:где )?можно (?:ли )?|(?:с )?возможностью (?:жить|проживания) )?с (?:домашними )?животными"
    r"|(?:где )?(?:разрешены|разрешают|принимают) (?:домашних |домашние )?животны[хе]"
)
PERIODS = {"monthly": ("per month", "/month", "al mes", "/mes", "в месяц", "/мес"),
           "nightly": ("per night", "/night", "por noche", "за ночь", "в сутки", "за сутки"),
           "weekly": ("per week", "/week", "por semana", "за неделю", "в неделю")}
NUMBERS = AMOUNTS | {word: i for i, word in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"])}
NUMBERS.update({word: i for i, word in enumerate(["cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez"])})
NUMBERS.update({"ноль": 0, "двое": 2, "два": 2, "две": 2, "одна": 1, "одной": 1, "одним": 1})
BUDGET_PREFIX = r"(?:under|(?:for )?up to|budget up to|no more than|at most|hasta|menos de|máximo|maximo|до|бюджет до|не дороже|не больше|максимум)"
ALTERNATIVE = r"(?:or|или|либо|o)"
BUDGET_NUMBER = r"([1-9][0-9]{0,5}(?:[.,][0-9]{1,2})?)"
EURO = r"(?:euros?|eur|евро|€)"
BUDGET_AMOUNT = rf"(?:€\s*)?{BUDGET_NUMBER}(?: ?{EURO})?"
BUDGET_AMOUNT_WITH_CURRENCY = rf"(?:€\s*{BUDGET_NUMBER}|{BUDGET_NUMBER}\s*{EURO})"
NUMBER_PATTERN = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(v) for v in sorted(NUMBERS, key=len, reverse=True)) + r")(?![\w-])")
AMENITIES = {"wifi": ("wifi", "wi-fi", "вайфай"), "internet": ("internet", "интернет", "интернетом"),
             "parking": ("parking", "aparcamiento", "парковка", "парковкой"),
             "lift": ("lift", "elevator", "ascensor", "лифт", "лифтом"),
             "air_conditioning": ("air conditioning", "aire acondicionado", "кондиционер", "кондиционером")}
REMOVALS = {"budget": ("budget", "presupuesto", "бюджет", "бюджета",
                      "ограничение бюджета", "ограничения бюджета", "ограничений по бюджету", "лимита по бюджету"),
            "geography": ("location", "ubicación", "место", "местоположение"),
            "party": ("party", "жильцов", "состав жильцов"),
            "pets": ("pets", "mascotas", "животных"),
            "smoking": ("smoking", "курение"),
            "deposit": ("deposit", "fianza", "депозит"),
            "dates": ("dates", "fechas", "даты"), "stay": ("stay", "срок"),
            "accommodation": ("housing type", "тип жилья"),
            **{k: v for k, v in BOOL_WORDS.items()}, "amenities": ("amenities", "удобства")}


def _alternatives(words):
    return "(?:" + "|".join(re.escape(v) for v in sorted(words, key=len, reverse=True)) + ")"


def _unrecognized_reason(clause: str) -> ClarificationReason:
    if re.search(r"\b" + ALTERNATIVE + r"\b", clause):
        return "alternatives"
    if re.match(BUDGET_PREFIX + r"\s+" + BUDGET_AMOUNT + r"(?=$|\s*[,;])", clause):
        return "budget_period"
    if re.match(BUDGET_PREFIX + r"\b|(?:budget|presupuesto|бюджет)\b", clause):
        return "budget"
    if re.match(r"(?:за |for |por )?\d+\s*(?:€|евро|euros?)", clause):
        return "budget"
    if re.match(r"(?:(?:a|an|un|una) )?(?:apartments?|flats?|pisos?|apartamentos?|квартир[ауы]?|дом|villas?|casas?)\b", clause):
        return "accommodation"
    if re.match(r"(?:(?:with|con|с) )?(?:pets?|mascotas?|animals?|(?:возможностью (?:проживания|жить) с )?(?:домашними )?животными|животных)\b", clause):
        return "pets"
    if re.match(r"(?:(?:from|del|с) )?\d{4}-|(?:from|del|с) \d|(?:dates?|fechas|даты)\b", clause):
        return "dates"
    if re.match(r"(?:in|on|en|в|на|рядом с|у моря|near|cerca de|province|provincia|провинци[яи]|"
                r"област[ьи]|регион[е]?|regi[oó]n|zone|district|район[е]?|zona|юг|север)\b", clause):
        return "location"
    if re.match(r"(?:(?:with|con|с) )?(?:(?:a|una) )?(?:swimming pool|pool|piscina|бассейн\w*|джакузи)\b", clause):
        return "amenities"
    if re.match(r"(?:deposit|fianza|депозит)\b", clause):
        return "deposit"
    if re.match(r"(?:(?:for|para|для) )?\d+ (?:people|persons?|personas?|человек(?:а)?|adults?|adultos?|взрослых|children|детей)\b", clause):
        return "party"
    return "unsupported"


def housing_patch(text, current, vocabulary):
    """Parse all clauses atomically; standalone requests replace the old search."""
    if (type(text) is not str or not 1 <= len(text) <= 2000
            or any(ord(c) < 32 and c not in "\t\r\n" for c in text)):
        raise ProviderFailure("INTENT_UNSUPPORTED")
    remaining = " ".join(_fold(text.translate(TRANSCRIPT_FORMATTING)).split())
    if remaining.startswith("¿") and remaining.endswith("?"):
        remaining = remaining[1:]
    remaining = remaining.rstrip(".!?…").strip()
    remaining = NUMBER_PATTERN.sub(lambda m: str(NUMBERS[m[0]]), remaining)
    # Recognize only complete search/politeness prefixes. Remaining words still
    # have to be consumed as typed conditions; no arbitrary prose is discarded.
    prefix = (
        rf"(?:please |пожалуйста |por favor )?(?:(?P<search>{SEARCH_VERB})|(?P<followup>{FOLLOWUP_PREFIX})|"
        r"i need(?: to rent)?|i want(?: to rent)?|can i rent|i would like to rent|i'd like to rent|"
        r"necesito|alquilar|quiero alquilar|quiero encontrar|quiero|me gustaría alquilar|"
        r"снять|(?:мне )?(?:нужна|нужен|нужно|нужны)|"
        r"(?:я )?хочу|(?:я )?бы хотел(?:а)? (?:снять|найти)|(?:как|можно) (?:снять|найти))"
    )
    search_prefix = re.compile(r"^(?:" + prefix + r"(?:\s*[,;]\s*|\s+))+")
    is_followup = False
    has_search_verb = False

    def strip_search_prefix(value):
        nonlocal is_followup, has_search_verb
        matched = search_prefix.match(value)
        if not matched:
            return value
        is_followup |= matched["followup"] is not None
        has_search_verb |= matched["search"] is not None
        return value[matched.end():]

    remaining = strip_search_prefix(remaining)
    changes, removed, amenity_values = {}, set(), []
    strength = "hard"
    explicit_place = False
    generic_housing = False
    party_counts = {}
    relationship = None
    party_strength = None
    amenity_strength = None
    named_pets = {}
    general_pets_strength = None

    def put(name, value):
        nonlocal explicit_place
        criterion = {"strength": strength, "value": value}
        if name in removed or (name in changes and changes[name] != criterion):
            clarification("conflict")
        if name == "dates":
            try:
                Dates.model_validate(value)
            except ValidationError:
                clarification("dates")
        changes[name] = criterion
        explicit_place |= name == "geography"

    def take(pattern):
        return re.match("(?:" + pattern + r")(?=$|[\s,;.!])", remaining)

    def accommodation_at(text):
        for kind, words in ACCOMMODATION.items():
            matched = re.match(_alternatives(words) + r"(?=$|[\s,;.!])", text)
            if matched:
                if kind == "apartment" and re.match(
                    r"\s+(?:с (?:\d+ |\w+ )?спальн|(?:de|con) (?:\d+|dos|tres|cuatro) (?:dormitorios?|habitaciones?)|with (?:\d+ )?bedrooms?)",
                    text[matched.end():],
                ):
                    clarification("accommodation")
                return kind, matched.end()
        return None

    iterations = 0
    clause_separator = re.compile(r"^(?:\s*[,;.]\s*(?:(?:and|и|y)\s+)?|\s+(?:(?:and|и|y)\s+)?)")
    while remaining:
        iterations += 1
        if iterations > 60:
            clarification()
        delimiter = clause_separator.match(remaining)
        if delimiter:
            remaining = remaining[delimiter.end():]
            if not remaining:
                break
        preference = take(r"preferably|preferiblemente|желательно")
        if preference:
            strength = "soft"
            remaining = remaining[preference.end():].lstrip()
            continue
        matched = None
        for name, words in REMOVALS.items():
            verbs = r"(?:remove(?: the)?|quita|убери)"
            if name == "budget":
                verbs = r"(?:remove(?: the)?|without(?: a)?|no|quita|sin|убери|без)"
            elif name == "pets":
                verbs = r"(?:remove(?: the)?|quita|убери|без)"
            matched = take(verbs + " " + _alternatives(words) + r"(?: limit)?")
            if not matched:
                matched = take(_alternatives(words) + r" (?:is not necessary|не обязателен|не обязательна|не нужен|не нужна)")
            if matched:
                if name in changes:
                    clarification("conflict")
                removed.add(name)
                break
        if matched:
            pass
        else:
            for mode, words in {"long": ("long term", "long-term", "larga temporada", "долгосрочно", "долгосрочная аренда"),
                                "holiday": ("holiday rental", "vacation rental", "alquiler vacacional", "посуточно", "краткосрочная аренда")}.items():
                matched = take(_alternatives(words))
                if matched:
                    put("rental_mode", mode)
                    break
        if not matched:
            accommodation = accommodation_at(remaining)
            if accommodation:
                kind, end = accommodation
                kinds = {kind}
                has_explicit_alternatives = False
                while (separator := re.match(r"\s+" + ALTERNATIVE + r"\s+", remaining[end:])):
                    has_explicit_alternatives = True
                    end += separator.end()
                    alternative = accommodation_at(remaining[end:])
                    if alternative is None:
                        clarification("alternatives")
                    alternate_kind, length = alternative
                    kinds.add(alternate_kind)
                    end += length
                if kind == "apartment" and not has_explicit_alternatives:
                    kinds.update(("room", "shared_room"))
                put("accommodation", {"kind": "any_of", "alternatives": sorted(kinds)} if len(kinds) > 1 else {"kind": kind})
                remaining = remaining[end:]
                strength = "hard"
                continue
        if not matched:
            matched = take(GENERIC_HOUSING)
            if matched:
                generic_housing = True
        if not matched:
            # Explicit cadence takes precedence over the monthly default.
            for period, words in PERIODS.items():
                matched = take(BUDGET_PREFIX + " " + BUDGET_AMOUNT + r"\s*" + _alternatives(words))
                if matched:
                    put("budget", {"amount": matched[1].replace(",", "."), "currency": "EUR", "period": period})
                    break
        if not matched:
            matched = take(BUDGET_PREFIX + " " + BUDGET_AMOUNT_WITH_CURRENCY)
            if matched:
                amount = matched[1] or matched[2]
                put("budget", {"amount": amount.replace(",", "."), "currency": "EUR", "period": "monthly"})
        if not matched:
            matched = take(
                r"(?:(?:in|en|в) )?(?:(?:the|la|el) )?(?:province(?: of)?|provincia(?: de)?|провинци[яи]|"
                r"област[ьи]|регион[е]?|region(?: of)?|regi[oó]n(?: de)?) (" + PROVINCE_PATTERN + r")"
            )
            if matched:
                put("geography", {"province_code": PROVINCES[matched[1]]})
        if not matched:
            matched = take(
                r"(?:(?:in|en|в) (?:(?:городе?|районе|municipio de|municipality of) )?|(?:район|город) )("
                + CITY_PATTERN + r")"
            )
            if matched:
                code = CITY_CODES[matched[1]]
                put("geography", {"province_code": code[:2], "municipality_code": code})
        if not matched:
            matched = take(TENERIFE)
            if matched:
                put("geography", {"province_code": "38", "island": "tenerife"})
        if not matched:
            matched = take(r"(?:zone|district|район|районе|zona) ([a-z0-9][a-z0-9_-]*)")
            if matched:
                geography = changes.get("geography", {}).get("value") or (current.criteria.geography.value.model_dump(exclude_none=True) if current.criteria.geography else {})
                if (geography.get("municipality_code"), matched[1]) not in vocabulary.zones:
                    clarification("location")
                geography = geography | {"zone_id": matched[1]}
                # Zone refines the explicitly selected or retained municipality.
                changes["geography"] = {"strength": strength, "value": geography}
        if not matched:
            matched = take(r"(?:for |para |для )?([1-9]|10|una|un) (?:people|persons?|personas?|человек(?:а)?)")
            if matched:
                count = 1 if matched[1] in {"un", "una"} else int(matched[1])
                if "persons" in party_counts and party_counts["persons"] != count:
                    clarification("party")
                party_counts["persons"] = count
                if party_strength and party_strength != strength:
                    clarification("party")
                party_strength = strength
        if not matched:
            matched = take(r"(?:for |para |для )?([1-9]|10) (adults?|adultos?|взрослых|взрослые|взрослый|взрослого)")
            if matched:
                if "adults" in party_counts and party_counts["adults"] != int(matched[1]):
                    clarification("party")
                party_counts["adults"] = int(matched[1])
                if party_strength and party_strength != strength:
                    clarification("party")
                party_strength = strength
        if not matched:
            matched = take(r"(0|[1-9]|10) (children|child|niños?|ninos?|детей|ребенок|ребенка)")
            if matched:
                if "children" in party_counts and party_counts["children"] != int(matched[1]):
                    clarification("party")
                party_counts["children"] = int(matched[1])
                if party_strength and party_strength != strength:
                    clarification("party")
                party_strength = strength
        if not matched:
            for rel, words in {"couple": ("a couple", "couple", "pareja", "пара", "пары"),
                               "family": ("family", "familia", "семья", "семьи"),
                               "friends": ("friends", "amigos", "друзья", "друзей")}.items():
                matched = take(_alternatives(words))
                if matched:
                    if relationship and relationship != rel:
                        clarification("party")
                    relationship = rel
                    if party_strength and party_strength != strength:
                        clarification("party")
                    party_strength = strength
                    break
        if not matched:
            for name, words in BOOL_WORDS.items():
                negative = take(r"(?:without|not|sin|без) " + _alternatives(words))
                if name == "furnished":
                    negative = negative or take(r"sin muebles|sin amueblar|unfurnished|without furniture")
                positive = take(r"(?:(?:with|con|с) )?" + _alternatives(words))
                matched = negative or positive
                if matched:
                    put(name, not bool(negative))
                    break
        if not matched:
            for code, words in AMENITIES.items():
                matched = take(r"(?:(?:with|con|с) )?" + _alternatives(words))
                if matched:
                    if code not in vocabulary.amenity_codes:
                        clarification("amenities")
                    amenity_values.append(code)
                    if amenity_strength and amenity_strength != strength:
                        clarification("conflict")
                    amenity_strength = strength
                    break
        if not matched:
            matched = take(r"(?:deposit|fianza|депозит) (?:up to |hasta |до )?(0|[1-9][0-9]{0,5}(?:[.,][0-9]{1,2})?) (eur|euros|евро|€|months?|mes|meses|месяц|месяца|месяцев)")
            if matched:
                amount, unit = matched[1].replace(",", "."), matched[2]
                if unit in {"eur", "euros", "евро", "€"}:
                    put("deposit", {"kind": "money", "amount": amount, "currency": "EUR", "period": "one_off"})
                elif Decimal(amount) == int(Decimal(amount)):
                    put("deposit", {"kind": "quantity", "value": int(Decimal(amount)), "unit": "months"})
                else:
                    clarification("deposit")
        if not matched:
            date_part = r"([0-9]{1,2}) (?:de )?(" + MONTH_PATTERN + r") (?:de )?([0-9]{4})"
            matched = take(r"(?:from|с|del) " + date_part + r" (?:to|до|по|al) " + date_part)
            if matched:
                put("dates", {"check_in": f"{matched[3]}-{MONTHS[matched[2]]:02d}-{int(matched[1]):02d}",
                              "check_out": f"{matched[6]}-{MONTHS[matched[5]]:02d}-{int(matched[4]):02d}"})
        if not matched:
            matched = take(r"(?:from |с |del )?(\d{4}-\d{2}-\d{2}) (?:to|до|al) (\d{4}-\d{2}-\d{2})")
            if matched:
                put("dates", {"check_in": matched[1], "check_out": matched[2]})
        if not matched:
            matched = take(r"(?:for|на|durante) ([1-9][0-9]{0,3}) (nights?|noches|ночей|ночи|months?|mes|meses|месяц|месяца|месяцев)")
            if matched:
                put("stay", {"value": int(matched[1]), "unit": "nights" if matched[2] in {"night", "nights", "noches", "ночей", "ночи"} else "months"})
        if not matched:
            matched = take(GENERAL_PETS)
            if matched:
                general_pets_strength = strength
                existing = current.criteria.pets
                if "pets" in removed:
                    clarification("conflict")
                if not named_pets and (existing is None or not isinstance(existing.value, tuple)):
                    put("pets", {"kind": "general_permission"})
        if not matched:
            for species, words in {"dog": ("dog", "dogs", "perro", "perros", "собакой", "собака", "собаки"),
                                   "cat": ("cat", "cats", "gato", "gatos", "котом", "кошкой", "кошка", "кошки")}.items():
                matched = take(r"(?:(?:with|con|с) )?(?:(?:a|my|mi|un|una|моей|моим) )?(?:(1|[2-9]|10) )?(?:(small|medium|large|маленькой|средней|большой) )?" + _alternatives(words))
                if matched:
                    size = {"маленькой": "small", "средней": "medium", "большой": "large"}.get(matched[2], matched[2]) or "unspecified"
                    pet = {"species": species, "size": size, "count": int(matched[1] or 1)}
                    if (species, size) in named_pets and named_pets[species, size] != pet:
                        clarification("conflict")
                    named_pets[species, size] = pet
                    previous = changes.get("pets", {}).get("value")
                    if not isinstance(previous, list):
                        existing_pets = current.criteria.pets.value if current.criteria.pets else ()
                        previous = [p.model_dump() for p in existing_pets] if isinstance(existing_pets, tuple) else []
                    if "pets" in removed:
                        clarification("conflict")
                    # A new species does not erase an existing other pet. A
                    # named species/size updates its own count only.
                    previous = [p for p in previous if (p["species"], p["size"]) != (species, size)]
                    changes["pets"] = {"strength": strength, "value": [*previous, pet]}
                    break
        if not matched:
            for scope, words in {"indoors": ("smoking indoors", "fumar dentro", "курение в помещении"),
                                 "outdoors": ("smoking outdoors", "fumar fuera", "курение на улице"),
                                 "balcony": ("smoking on balcony", "курение на балконе"),
                                 "terrace": ("smoking on terrace", "курение на террасе")}.items():
                matched = take(_alternatives(words))
                if matched:
                    put("smoking", {"scope": scope})
                    break
        if not matched:
            # Accept a complete, unambiguous municipality name without a
            # preposition once all ordinary condition forms have had priority.
            matched = take("(" + CITY_PATTERN + ")")
            if matched:
                code = CITY_CODES[matched[1]]
                put("geography", {"province_code": code[:2], "municipality_code": code})
        if not matched:
            clarification(_unrecognized_reason(remaining))
        remaining = remaining[matched.end():]
        if iterations == 1 and explicit_place:
            # "Adeje, find me a room" is also a complete request.
            remaining = strip_search_prefix(clause_separator.sub("", remaining))
        strength = "hard"
    standalone = explicit_place and (has_search_verb or generic_housing or "accommodation" in changes) and not is_followup
    if party_counts or relationship:
        previous_party = None if standalone else current.criteria.party
        previous = previous_party.value.model_dump() if previous_party else {}
        ages = {k: v for k, v in party_counts.items() if k != "persons"}
        total = party_counts.get("persons")
        if total is not None and not ages:
            if "adults" in previous:
                # A neutral follow-up cannot erase an already known child or
                # relationship constraint or guess which age count changed.
                if previous["adults"] + previous["children"] != total:
                    clarification("party")
                party = previous
            else:
                if relationship:
                    clarification("party")
                party = {"persons": total}
        else:
            # Complete age-specific refinements may replace a neutral total;
            # partial ones still need a previously explicit age composition.
            party = (previous if "adults" in previous else {}) | ages
            if not {"adults", "children"} <= party.keys():
                clarification("party")
            if total is not None and party["adults"] + party["children"] != total:
                clarification("party")
        if "persons" not in party:
            party["relationship"] = relationship or previous.get("relationship", "unspecified")
        strength = party_strength or "hard"
        put("party", party)
    if amenity_values:
        strength = amenity_strength or "hard"
        previous = current.criteria.amenities.value if not standalone and current.criteria.amenities else ()
        put("amenities", sorted(set(amenity_values) | set(previous)))
    if standalone:
        if named_pets:
            changes["pets"]["value"] = list(named_pets.values())
        elif general_pets_strength:
            strength = general_pets_strength
            put("pets", {"kind": "general_permission"})
        removed.update(current.criteria.model_fields_set - changes.keys() - {"rental_mode"})
    if generic_housing and "accommodation" not in changes and current.criteria.accommodation:
        removed.add("accommodation")
    try:
        patch = IntentPatch.model_validate_json(json.dumps({"schema_version": "ai-search.v1",
            "session_id": str(current.session_id), "expected_version": current.version,
            "set": changes, "remove": sorted(removed)}))
        candidate = apply_patch(current, patch)
        vocabulary.validate(candidate.criteria)
    except ValidationError as error:
        clarification("dates" if any(item["type"] == "dates_stay_conflict" for item in error.errors()) else "unsupported")
    except (ValueError, TypeError):
        clarification()
    if _criteria_state(candidate.criteria) == _criteria_state(current.criteria):
        raise ProviderFailure("INTENT_NO_CHANGE")
    return patch


def canonical_patch(patch):
    return json.dumps(patch.model_dump(mode="json", include={"set", "remove"}, exclude_none=True),
                      sort_keys=True, ensure_ascii=True, separators=(",", ":"))


class HousingGate:
    def __init__(self, vocabulary):
        self.vocabulary = vocabulary

    async def prepare(self, text, current):
        patch = housing_patch(text, current, self.vocabulary)
        # Explicit schema-generated conditions only; no raw request/history,
        # identity, address, listing, source data or user-selected catalog code.
        return OutboundIntentInput(schema_version="ai-intent-input.v1", provider="deepseek",
            purpose="intent_patch", text="Apply this rental criteria patch: " + canonical_patch(patch),
            criteria=current.criteria)


def validate_housing_result(current, actual, expected):
    if (_criteria_state(apply_patch(current, actual).criteria)
            != _criteria_state(apply_patch(current, expected).criteria)):
        raise ProviderFailure("PILOT_SEMANTIC_RESULT_REJECTED")
