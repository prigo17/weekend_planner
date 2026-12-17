import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import combinations, permutations
from math import asin, ceil, cos, radians, sin, sqrt

from catalog import DEMO_PLACES, demo_city_for, demo_walk, maps_search
from models import (
    Category,
    City,
    CityChoice,
    CityView,
    DraftStop,
    Intent,
    Itinerary,
    ItineraryDraft,
    MAX_DRAFT_STOPS,
    MoneyRange,
    NeedsInput,
    NoPlan,
    Place,
    PlanMode,
    Planned,
    PlanRequest,
    PlanResult,
    StarterOutline,
    StarterPlan,
    StarterReason,
    StarterStep,
    Stop,
    SuggestedPlace,
    TraceStep,
    Visit,
    clock,
)
from providers import GoogleMaps, Providers, ProviderTimeout, ProviderUnavailable


ACTIVITY_TERMS: dict[Category, tuple[str, ...]] = {
    "sightseeing": (
        "sightseeing", "monument", "monuments", "landmark", "landmarks", "scenic", "viewpoint", "viewpoints",
        "fort", "forts", "palace", "palaces", "architecture", "photography", "photos", "pictures",
    ),
    "park": ("park", "parks", "walk", "walks", "walking", "nature", "outdoors", "garden"),
    "museum": ("museum", "museums", "art", "culture", "history", "gallery"),
    "books": ("book", "books", "bookshop", "bookshops", "reading", "library"),
    "music": ("music", "records", "concert", "concerts", "vinyl"),
    "market": ("market", "markets", "shopping", "shops"),
    "food": ("food", "coffee", "cafés", "cafe", "cafes", "lunch", "breakfast", "restaurants"),
}
SEARCH_TERMS = {
    "sightseeing": "historic landmarks and tourist attractions",
    "park": "public parks",
    "museum": "museums and art galleries",
    "books": "bookshops",
    "music": "record stores",
    "market": "local markets",
}
STOP_LABELS = {
    "sightseeing": "a sightseeing stop",
    "park": "an outdoor walk",
    "museum": "a museum or gallery visit",
    "books": "a bookshop stop",
    "music": "a music stop",
    "market": "a market visit",
    "food": "a meal",
}
VEGETARIAN = {"vegetarian", "veg", "vegetarian food", "vegetarian options"}
QUIET = {"avoid crowded places", "avoid crowds", "prefer quiet places", "low crowds", "quiet"}
# Match only generic phrases so new activities and detailed descriptions go straight to the planner.
VAGUE_PREFERENCE = re.compile(
    r"(?:(?:i want to do|i feel like|looking for|up for) )?"
    r"(?:(?:anything|something)(?: (?:different|fun|good|interesting|new|nice|to do))?"
    r"|not sure|no preference|open to (?:anything|suggestions)|whatever(?: works)?|fun|things to do)"
)
LUNCH_START = 12 * 60
MAX_BACKUP_SEARCHES = 3
MAX_ROUTE_REPAIRS = 2
MIN_DRAFT_VISIT = {"food": 35, "sightseeing": 35, "museum": 35}
WalkTime = Callable[[Place, Place], int | None]


@dataclass(frozen=True)
class PlanningRun:
    result: PlanResult
    intent: Intent | None = None
    mode: PlanMode = "fallback"
    city: City | None = None
    candidates: tuple[Place, ...] = ()
    drafted: bool = False
    starter_draft: ItineraryDraft | None = None


class PlannerTrace:
    def __init__(self, on_step: Callable[[TraceStep], None] | None = None):
        self.steps: list[TraceStep] = []
        self.on_step = on_step

    def add(self, step: str, summary: str, status="ok") -> None:
        entry = TraceStep(step=step, status=status, summary=summary)
        self.steps.append(entry)
        if self.on_step:
            self.on_step(entry)


def interest_categories(request: PlanRequest) -> list[Category]:
    categories = []
    for interest in request.interests:
        words = set(re.findall(r"\w+", interest.casefold()))
        for category, terms in ACTIVITY_TERMS.items():
            if words.intersection(terms) and category not in categories:
                categories.append(category)
    if "sightseeing" not in categories and set(re.findall(r"\w+", request.mood.casefold())).intersection(
        ACTIVITY_TERMS["sightseeing"]
    ):
        categories.append("sightseeing")
    return categories


def requests_lunch(request: PlanRequest) -> bool:
    return bool(re.search(r"\blunch\b", " ".join([request.mood, *request.interests]), re.IGNORECASE))


def rules_intent(request: PlanRequest) -> Intent:
    mood_words = set(re.findall(r"\w+", request.mood.casefold()))
    if mood_words.intersection({"tired", "quiet", "relax", "relaxed", "gentle", "slow", "calm"}):
        pace = "gentle"
    elif mood_words.intersection({"energetic", "active", "adventurous"}):
        pace = "active"
    else:
        pace = "steady"
    activities = [category for category in interest_categories(request) if category != "food"]
    if "sightseeing" in activities:
        activities.remove("sightseeing")
        activities.insert(0, "sightseeing")
    return Intent(pace=pace, activities=(activities or ["park", "museum"])[:2])


def normalized_constraints(request: PlanRequest) -> set[str]:
    return {" ".join(value.casefold().split()) for value in request.constraints}


def validate_constraints(request: PlanRequest, trace: PlannerTrace) -> NeedsInput | None:
    unsupported = sorted(normalized_constraints(request) - VEGETARIAN - QUIET)
    if unsupported:
        trace.add("validate_constraints", "One constraint needs clarification.", "warning")
        return NeedsInput(
            field="constraints",
            question=f"How should we handle “{unsupported[0]}”? The planner can check vegetarian options and prefer quieter stops. Edit the constraint to continue.",
            trace=trace.steps,
        )
    return None


def clarify_interests(request: PlanRequest, trace: PlannerTrace) -> NeedsInput | None:
    if request.skip_interest_question:
        return None
    for preference in (request.mood, *request.interests):
        words = " ".join(re.findall(r"\w+", preference.casefold()))
        if words and not VAGUE_PREFERENCE.fullmatch(words):
            return None
    trace.add("clarify_interests", "Asked what activity to plan around.", "warning")
    return NeedsInput(
        field="interests",
        question="What would you most like to do on Saturday?",
        suggested_interests=["Sightseeing", "Outdoor walks", "Museums"],
        trace=trace.steps,
    )


def schedule(
    places: tuple[Place, ...],
    request: PlanRequest,
    walk: WalkTime,
    *,
    lunch: bool,
    allow_shorter: bool = False,
) -> list[Visit] | None:
    cursor = request.start
    visits = []
    for place in places:
        minutes_walking = walk(visits[-1].place, place) if visits else 0
        if minutes_walking is None:
            return None
        earliest = cursor + minutes_walking
        if lunch and place.category == "food":
            earliest = max(earliest, LUNCH_START)
        visit_minutes = place.visit_minutes
        if place.category == "park":
            visit_minutes = min(visit_minutes, request.available_time)
        for opens, closes in place.saturday_hours or ():
            start = max(earliest, opens)
            latest = min(request.end, closes)
            planned_minutes = visit_minutes
            if allow_shorter:
                planned_minutes = min(visit_minutes, latest - start)
            minimum = min(visit_minutes, MIN_DRAFT_VISIT.get(place.category, 20))
            end = start + planned_minutes
            if planned_minutes >= minimum and end <= latest and (not visits or start - earliest <= 45):
                visits.append(Visit(place, start, end, minutes_walking))
                cursor = end
                break
        else:
            return None
    return visits


def has_evidence(place: Place, request: PlanRequest, vegetarian: bool) -> bool:
    return (
        place.saturday_hours is not None
        and place.price is not None
        and place.currency == request.currency
        and (not vegetarian or place.category != "food" or place.vegetarian is not None)
    )


def candidates_for(
    places: list[Place], request: PlanRequest
) -> tuple[list[Place], list[Place]]:
    vegetarian = bool(normalized_constraints(request) & VEGETARIAN)
    documented = [place for place in places if has_evidence(place, request, vegetarian)]
    eligible = [
        place
        for place in documented
        if not vegetarian or place.category != "food" or place.vegetarian is True
    ]
    if request.budget > 0:
        eligible.extend(
            place
            for place in places
            if place.price is None
            and place.saturday_hours
            and place.currency == request.currency
            and (
                place.category == "sightseeing"
                or (place.draft_reason and place.category in {"park", "museum"})
                or (place.draft_reason and place.category == "food" and (not vegetarian or place.vegetarian is True))
            )
        )
    return documented, eligible


def upper_cost(places: tuple[Place, ...]) -> int:
    return sum(place.price[1] for place in places if place.price is not None)


def scheduled_minutes(visits: list[Visit]) -> int:
    return sum(visit.end - visit.start + visit.walk for visit in visits)


def rank_schedule(
    visits: list[Visit], interests: set[str], intent: Intent, gentle: bool, prefer_meal: bool
) -> tuple:
    categories = {visit.place.category for visit in visits}
    return (
        len(categories & interests),
        len(categories.intersection(intent.activities)),
        ("food" in categories and prefer_meal),
        (gentle and visits[0].place.category == "park"),
        -len(visits) if gentle else len(categories),
        -sum(visit.walk for visit in visits),
        -visits[0].start,
        -upper_cost(tuple(visit.place for visit in visits)),
    )


def choose_visits(
    places: list[Place],
    request: PlanRequest,
    intent: Intent,
    walk: WalkTime,
    preferred: tuple[str, ...] = (),
    *,
    drafted: bool = False,
) -> list[Visit]:
    best: list[Visit] = []
    best_rank = None
    interests = set(interest_categories(request))
    gentle = intent.pace == "gentle" or bool(normalized_constraints(request) & QUIET)
    lunch = requests_lunch(request)
    prefer_meal = request.available_time >= 90
    sightseeing = "sightseeing" in intent.activities
    picks = combinations if drafted else permutations
    limit = MAX_DRAFT_STOPS if drafted else 3
    if drafted:
        places = sorted(places, key=lambda place: place.draft_order if place.draft_order is not None else limit)
    requested_meal = lunch or "food" in interests
    target = request.available_time * 0.85
    for count in range(1, min(len(places), limit) + 1):
        for combination in picks(places, count):
            if drafted and len({place.place_id for place in combination}) != count:
                continue
            if drafted:
                positions = [place.draft_order for place in combination if place.draft_order is not None]
                if len(set(positions)) != len(positions):
                    continue
            categories = [place.category for place in combination]
            landmarks = categories.count("sightseeing")
            distinct_stops = len(set(categories))
            if sightseeing and landmarks == 2:
                distinct_stops += 1
            if not drafted and distinct_stops < count:
                continue
            if not drafted and landmarks and "food" in categories and categories[-1] != "food":
                continue
            unpriced = sum(place.price is None for place in combination)
            if upper_cost(combination) + unpriced > request.budget:
                continue
            visits = schedule(combination, request, walk, lunch=lunch, allow_shorter=drafted)
            if visits:
                rank = rank_schedule(visits, interests, intent, gentle, prefer_meal)
                if drafted:
                    activity = any(category != "food" for category in categories)
                    planned = scheduled_minutes(visits)
                    draft_names = sum(place.named_in_draft for place in combination)
                    rank = (
                        activity and requested_meal and "food" in categories,
                        activity,
                        planned >= target,
                        draft_names if planned >= target else 0,
                        planned - sum(visit.walk for visit in visits),
                        *rank,
                    )
                elif sightseeing:
                    rank = (landmarks > 0 and "food" in categories, landmarks, -unpriced, *rank)
                if preferred:
                    retained = tuple(place.place_id for place in combination if place.place_id in preferred)
                    same_order = retained == tuple(place_id for place_id in preferred if place_id in retained)
                    rank = (len(retained), same_order, *rank)
                if best_rank is None or rank > best_rank:
                    best, best_rank = visits, rank
    return best


def fit_reason(place: Place, intent: Intent, request: PlanRequest) -> str:
    if place.draft_reason:
        return place.draft_reason
    if place.category == "food" and normalized_constraints(request) & VEGETARIAN:
        meal = "lunch" if requests_lunch(request) else "meal"
        return f"A nearby {meal} with listed vegetarian options fits your food interest and budget."
    if place.category == "park" and (intent.pace == "gentle" or normalized_constraints(request) & QUIET):
        return "A self-paced outdoor walk suits a lower-energy Saturday and gives you room to take breaks."
    reasons = {
        "sightseeing": "A landmark visit gives you time to explore and take photos at your own pace.",
        "park": "A walk in green space gives you a flexible outdoor stop.",
        "museum": "A short gallery visit gives your Saturday a dose of local culture.",
        "books": "Time to browse at your own pace fits your interest in books.",
        "music": "A place to browse for music fits your interests without relying on an event booking.",
        "market": "A short browse of local shops makes time for your interests.",
        "food": "A meal stop gives you time to sit down and try something local.",
    }
    return reasons[place.category]


def missed_interests(request: PlanRequest, included: set[Category]) -> list[Category]:
    requested = interest_categories(request)
    if requests_lunch(request) and "food" not in requested:
        requested.insert(0, "food")
    return [category for category in requested if category not in included]


def trade_off_note(request: PlanRequest, missing: list[Category], reasons: dict[Category, str]) -> str | None:
    notes = []
    groups: dict[str | None, list[str]] = {}
    lunch = requests_lunch(request)
    for category in missing:
        if category == "food" and lunch and request.end <= LUNCH_START:
            notes.append("Lunch was left out because this outing ends by noon.")
            continue
        label = "lunch" if category == "food" and lunch else STOP_LABELS[category]
        groups.setdefault(reasons.get(category), []).append(label)
    for reason, labels in groups.items():
        subject = " and ".join(labels) if len(labels) <= 2 else ", ".join(labels[:-1]) + f", and {labels[-1]}"
        verb = "was" if len(labels) == 1 else "were"
        explanation = f"because {reason}" if reason else "of this plan"
        notes.append(f"{subject.capitalize()} {verb} left out {explanation}.")
    return " ".join(notes) or None


def itinerary_trade_off(
    visits: list[Visit], places: list[Place], eligible: list[Place], request: PlanRequest,
    walking_changes: set[Category], *, drafted: bool,
) -> str | None:
    selected = tuple(visit.place for visit in visits)
    missing = missed_interests(request, {place.category for place in selected})
    reserved = upper_cost(selected) + sum(place.price is None for place in selected)
    vegetarian = bool(normalized_constraints(request) & VEGETARIAN)
    lunch = requests_lunch(request)
    reasons: dict[Category, str] = {}
    for category in missing:
        options = [place for place in places if place.category == category]
        if vegetarian and category == "food" and options and not any(place.vegetarian is True for place in options):
            reasons[category] = "the listings did not confirm vegetarian options"
            continue
        if options and all(place.saturday_hours is None for place in options):
            reasons[category] = "the listings did not provide Saturday opening hours"
            continue
        candidates = [place for place in eligible if place.category == category]
        if not candidates:
            if request.budget == 0 and category == "food":
                reasons[category] = "no free meal could be confirmed for the zero-spend budget"
            elif not options:
                reasons[category] = "there was no matching stop in the available listings"
            elif all(place.price is None or place.currency != request.currency for place in options):
                reasons[category] = "the listings did not provide usable prices"
            continue
        if all(reserved + upper_cost((place,)) + (place.price is None) > request.budget for place in candidates):
            reasons[category] = "adding it to these stops would exceed your budget"
        elif not any(schedule((place,), request, shortlist_walk, lunch=lunch, allow_shorter=drafted) for place in candidates):
            reasons[category] = "the listed hours and visit lengths did not fit your time window"
        elif category in walking_changes:
            reasons[category] = "the walking checks changed which stops could fit together"
    return trade_off_note(request, missing, reasons)


def render_itinerary(
    visits: list[Visit], city: City, request: PlanRequest, intent: Intent, trade_off: str | None,
) -> Itinerary:
    known_maximum = upper_cost(tuple(visit.place for visit in visits))
    unpriced_meals = sum(visit.place.price is None and visit.place.category == "food" for visit in visits)
    unpriced_entries = sum(visit.place.price is None and visit.place.category != "food" for visit in visits)
    remaining = request.budget - known_maximum
    meal_cap = min(max(1, request.budget // 2), remaining // (unpriced_meals + unpriced_entries)) if unpriced_meals else 0
    entry_cap = (remaining - meal_cap * unpriced_meals) // unpriced_entries if unpriced_entries else 0
    stops = []
    for visit in visits:
        place = visit.place
        price = place.price
        reason = fit_reason(place, intent, request)
        entry_fee_cap = None
        meal_budget_cap = None
        if price is None:
            if place.category == "food":
                meal_budget_cap = meal_cap
                price = (0, meal_cap)
                reason += " Check menu prices against the displayed meal cap."
            else:
                entry_fee_cap = entry_cap
                price = (0, entry_cap)
                reason += " Confirm that admission fits the displayed spending cap."
        stops.append(
            Stop(
                place_id=place.place_id,
                name=place.name,
                address=place.address,
                maps_url=place.maps_url,
                start_time=clock(visit.start),
                end_time=clock(visit.end),
                walking_minutes_from_previous=visit.walk,
                estimated_cost=MoneyRange(min=price[0], max=price[1]),
                entry_fee_cap=entry_fee_cap,
                meal_budget_cap=meal_budget_cap,
                why_it_fits=reason,
                source_url=place.source_url,
                attributions=place.attributions,
                draft_order=place.draft_order,
            )
        )
    return Itinerary(
        city=CityView(name=city.name, region=city.region, country_code=city.country_code),
        currency=request.currency or "INR",
        source=city.source,
        duration_minutes=visits[-1].end - visits[0].start,
        window_start=clock(request.start),
        window_end=clock(request.end),
        scheduled_minutes=scheduled_minutes(visits),
        estimated_cost=MoneyRange(
            min=sum(stop.estimated_cost.min for stop in stops),
            max=sum(stop.estimated_cost.max for stop in stops),
        ),
        stops=stops,
        trade_off=trade_off,
    )


def draft_starter_steps(
    request: PlanRequest, draft: ItineraryDraft, location: str,
) -> tuple[list[StarterStep], str | None]:
    blocks = []
    seen = set()
    reasons: dict[Category, str] = {}
    cursor = request.start
    lunch = requests_lunch(request)
    for stop in draft.stops:
        name = stop.name.casefold()
        meal = stop.category == "food"
        if name in seen:
            continue
        if meal and request.budget == 0:
            reasons["food"] = "the zero-spend starter plan has no meal allowance"
            continue
        start = max(cursor, LUNCH_START) if meal and lunch else cursor
        end = min(start + stop.visit_minutes, request.end)
        if end - start < 15:
            reasons[stop.category] = "there was not enough time after the other suggested stops"
            continue
        blocks.append((stop, start, end))
        seen.add(name)
        cursor = end + 15

    if not blocks:
        return [], None
    cap = request.budget // len(blocks)
    vegetarian = bool(normalized_constraints(request) & VEGETARIAN)
    steps = []
    for stop, start, end in blocks:
        checks = ["Confirm Saturday opening hours and prices within this spending cap."]
        if steps:
            checks.append("Check travel time from the previous stop.")
        if vegetarian and stop.category == "food":
            checks.append("Confirm the menu has vegetarian options.")
        steps.append(StarterStep(
            activity=stop.name,
            start_time=clock(start),
            end_time=clock(end),
            spend_cap=cap,
            search_url=maps_search(f"{stop.name} in {location}"),
            why_it_fits=stop.reason,
            checks=checks,
        ))
    missing = missed_interests(request, {stop.category for stop, _, _ in blocks})
    drafted_categories = {stop.category for stop in draft.stops}
    for category in missing:
        if category not in drafted_categories:
            reasons[category] = "the draft did not include a matching stop"
    return steps, trade_off_note(request, missing, reasons)


def starter_plan(
    request: PlanRequest,
    intent: Intent,
    trace: PlannerTrace,
    reason: StarterReason = "lookup_unavailable",
    city: City | None = None,
    suggestions: tuple[Place, ...] = (),
    *,
    draft: ItineraryDraft | None = None,
) -> StarterPlan:
    location = city.label if city else ", ".join(
        part for part in (request.city, request.region, request.country_code) if part
    )
    currency = request.currency or "INR"
    window = {"window_start": clock(request.start), "window_end": clock(request.end)}
    draft_steps, draft_trade_off = draft_starter_steps(request, draft, location) if draft else ([], None)
    if draft_steps:
        trace.add("build_starter_plan", "Used the draft to suggest stops, visit times and spending caps.", "warning")
        return StarterPlan(
            outline=StarterOutline(
                location=location, currency=currency, steps=draft_steps, source="ai", trade_off=draft_trade_off, **window,
            ),
            reason=reason,
            trace=trace.steps,
        )
    category = intent.activities[0]
    include_food = request.budget > 0 and request.available_time >= 90
    activity_minutes = min(60, request.available_time - 45) if include_food else min(60, request.available_time)
    activity_cap = 0 if category == "park" else request.budget // 3
    activity_end = request.start + activity_minutes
    activity_suggestion = next((place for place in suggestions if place.category == category), None)
    steps = [
        StarterStep(
            activity=f"Browse {SEARCH_TERMS[category]} nearby",
            start_time=clock(request.start),
            end_time=clock(activity_end),
            spend_cap=activity_cap,
            search_url=maps_search(f"{SEARCH_TERMS[category]} in {location}"),
            why_it_fits="An easy first stop gives you room to choose what feels right on the day.",
            checks=["Confirm Saturday opening hours.", f"Pick a stop within the {request.currency} {activity_cap} cap."],
            suggested_place=suggested_place(activity_suggestion),
        ),
    ]
    meal_start = activity_end + 15
    if requests_lunch(request):
        meal_start = max(meal_start, LUNCH_START)
    scheduled: set[Category] = {category}
    if include_food and meal_start < request.end:
        vegetarian = bool(normalized_constraints(request) & VEGETARIAN)
        food_query = "vegetarian cafés and restaurants" if vegetarian else "cafés and restaurants"
        meal_cap = min(request.budget - activity_cap, request.budget // 2)
        food_suggestion = next(
            (
                place for place in suggestions
                if place.category == "food" and (not vegetarian or place.vegetarian is not False)
            ),
            None,
        )
        steps.append(
            StarterStep(
                activity="Pick a nearby meal stop",
                start_time=clock(meal_start),
                end_time=clock(min(request.end, meal_start + 45)),
                spend_cap=meal_cap,
                search_url=maps_search(f"{food_query} in {location}"),
                why_it_fits="A nearby meal keeps the outing easy to adjust.",
                checks=[
                    "Confirm the menu has vegetarian options." if vegetarian else "Check the menu before going.",
                    f"Confirm walking time and a meal within the {request.currency} {meal_cap} cap.",
                ],
                suggested_place=suggested_place(food_suggestion),
            )
        )
        scheduled.add("food")
    missing = missed_interests(request, scheduled)
    reasons = {item: "this starter outline covers one primary activity and a meal block when it fits" for item in missing}
    if request.budget == 0:
        reasons["food"] = "the zero-spend starter plan has no meal allowance"
    trace.add("build_starter_plan", "Prepared time blocks and suggested spending caps.", "warning")
    return StarterPlan(
        outline=StarterOutline(
            location=location, currency=currency, steps=steps, trade_off=trade_off_note(request, missing, reasons), **window,
        ),
        reason=reason,
        trace=trace.steps,
    )


def suggested_place(place: Place | None) -> SuggestedPlace | None:
    if place:
        return SuggestedPlace(name=place.name, maps_url=place.maps_url, attributions=place.attributions)
    return None


def show_no_plan(
    request: PlanRequest, documented: list[Place], eligible: list[Place], trace: PlannerTrace
) -> NoPlan:
    trace.add("build_itinerary", "Checked costs, Saturday hours and travel. No complete stop fits.", "warning")
    if documented and not eligible:
        field = "constraints"
        message = "The available stops conflict with your constraints."
        next_step = "Try a different area or adjust your constraints."
    elif eligible and all(place.price and place.price[1] > request.budget for place in eligible):
        field = "budget"
        message = "The available stops exceed your budget."
        next_step = "Try increasing your budget."
    else:
        field = "available_time"
        message = "The available stops do not fit your Saturday window."
        next_step = "Try an earlier start or a longer window."
    return NoPlan(field=field, message=message, next_step=next_step, trace=trace.steps)


async def draft_itinerary(request: PlanRequest, providers: Providers) -> tuple[ItineraryDraft | None, bool]:
    if providers.ai:
        try:
            return await providers.ai.draft(request), False
        except ProviderTimeout:
            return None, True
        except ProviderUnavailable:
            pass
    return None, False


def draft_intent(draft: ItineraryDraft, request: PlanRequest) -> Intent:
    categories = [stop.category for stop in draft.stops if stop.category != "food"]
    if "sightseeing" in interest_categories(request):
        categories.insert(0, "sightseeing")
    activities = list(dict.fromkeys(categories))[:2]
    return Intent(pace=draft.pace, activities=activities or rules_intent(request).activities)


async def resolve_city(request: PlanRequest, providers: Providers) -> list[City] | None:
    if providers.maps:
        try:
            return await providers.maps.cities(request)
        except ProviderUnavailable:
            pass
    return None


async def search_places(
    maps: GoogleMaps, city: City, category: Category, query: str, currency: str, anchor: Place | None = None, *, page_size: int = 6
) -> list[Place] | None:
    try:
        return await maps.search(city, category, query, currency, anchor, page_size=page_size)
    except ProviderUnavailable:
        return None


async def live_candidates(
    maps: GoogleMaps, city: City, request: PlanRequest, intent: Intent, trace: PlannerTrace
) -> tuple[list[Place], bool]:
    currency = request.currency or "INR"
    categories = list(dict.fromkeys(intent.activities))
    batches = await asyncio.gather(
        *(search_places(maps, city, category, SEARCH_TERMS[category], currency) for category in categories)
    )
    activities = [place for batch in batches if batch for place in batch]
    activities_failed = any(batch is None for batch in batches)
    activity_summary = f"Found {len(activities)} activity listings in {city.name}."
    if activities_failed:
        activity_summary += " One or more activity searches were unavailable."
    trace.add("find_activities", activity_summary, "warning" if activities_failed else "ok")
    food = []
    food_failed = False
    if not maps.places_quota_exhausted and request.budget > 0 and (
        request.available_time >= 90 or "food" in interest_categories(request) or requests_lunch(request)
    ):
        query = "vegetarian restaurants" if normalized_constraints(request) & VEGETARIAN else "cafés and restaurants"
        _, eligible_activities = candidates_for(activities, request)
        eligible_activities.sort(key=lambda place: place.category != "sightseeing")
        anchor = next((place for place in eligible_activities + activities if place.location), None)
        food = await search_places(maps, city, "food", query, currency, anchor)
        food_failed = food is None
        summary = "The food search was unavailable." if food_failed else f"Found {len(food)} food listings."
        trace.add("find_food", summary, "warning" if food_failed else "ok")
    unique = {place.place_id: place for place in activities + (food or [])}
    return list(unique.values()), activities_failed or food_failed


def usable_draft_place(place: Place, stop: DraftStop, request: PlanRequest, reason: str) -> Place | None:
    minutes = stop.visit_minutes
    if place.category == "sightseeing" and re.search(r"\b(gate|statue|clock tower|viewpoint|ghat)\b", place.name, re.IGNORECASE):
        minutes = min(minutes, 30)
    candidate = replace(place, visit_minutes=minutes, draft_reason=reason)
    _, eligible = candidates_for([candidate], request)
    if not eligible or upper_cost((candidate,)) + (candidate.price is None) > request.budget:
        return None
    if schedule((candidate,), request, shortlist_walk, lunch=requests_lunch(request), allow_shorter=True):
        return candidate
    return None


async def verify_draft_places(
    maps: GoogleMaps, city: City, request: PlanRequest, draft: ItineraryDraft, intent: Intent, trace: PlannerTrace
) -> tuple[list[Place], bool]:
    currency = request.currency or "INR"
    alternative_reason = "This nearby alternative fits the activity and keeps the outing in the same area."

    async def match(stop: DraftStop, name: str, reason: str) -> tuple[Place | None, bool]:
        try:
            matches = await maps.named_places(city, stop.category, name, currency)
        except ProviderUnavailable:
            return None, True
        for place in matches:
            if candidate := usable_draft_place(place, stop, request, reason):
                return replace(candidate, named_in_draft=True), False
        return None, False

    primary = await asyncio.gather(*(match(stop, stop.name, stop.reason) for stop in draft.stops))
    places = [place for place, _ in primary]
    lookup_failed = any(failed for _, failed in primary)
    missing = [index for index, place in enumerate(places) if place is None]
    missing.sort(key=lambda index: draft.stops[index].category != "food")
    backups = [index for index in missing if draft.stops[index].backup and draft.stops[index].backup != draft.stops[index].name]
    attempted = [] if maps.places_quota_exhausted else backups[:MAX_BACKUP_SEARCHES]
    replacements = await asyncio.gather(*(
        match(draft.stops[index], draft.stops[index].backup, alternative_reason) for index in attempted
    ))
    for index, (place, failed) in zip(attempted, replacements):
        places[index] = place
        lookup_failed = lookup_failed or failed

    verified = ordered_draft_places(places)
    estimate = choose_visits(verified, request, intent, shortlist_walk, drafted=True)
    if not maps.places_quota_exhausted and verified and scheduled_minutes(estimate) < request.available_time * 0.85 and (
        len(estimate) < len(draft.stops) or len(draft.stops) >= 3
    ):
        repaired, repair_failed = await repair_draft_area(maps, city, request, draft, places)
        lookup_failed = lookup_failed or repair_failed
        alternative = choose_visits(repaired, request, intent, shortlist_walk, drafted=True)
        if draft_coverage(alternative, request) > draft_coverage(estimate, request):
            verified = repaired
            trace.add("repair_draft_area", "Replaced disconnected stops with verified places in the same walkable area.")
    verified_slots = len({place.draft_order for place in verified})
    trace.add(
        "verify_drafted_places", f"Found verified listings for {verified_slots} of {len(draft.stops)} itinerary stops.",
        "ok" if verified_slots == len(draft.stops) else "warning",
    )
    return verified, lookup_failed


def ordered_draft_places(places: list[Place | None]) -> list[Place]:
    unique = {}
    for index, place in enumerate(places):
        if place:
            unique.setdefault(place.place_id, replace(place, draft_order=index))
    return list(unique.values())


def draft_coverage(visits: list[Visit], request: PlanRequest) -> tuple:
    categories = {visit.place.category for visit in visits}
    requested_meal = requests_lunch(request) or "food" in interest_categories(request)
    return requested_meal and "food" in categories and len(categories) > 1, scheduled_minutes(visits)


async def repair_draft_area(
    maps: GoogleMaps, city: City, request: PlanRequest, draft: ItineraryDraft, places: list[Place | None]
) -> tuple[list[Place], bool]:
    verified = [place for place in places if place and place.location]
    if not verified:
        return [], False

    def area_rank(place: Place) -> tuple:
        neighbours = [other for other in verified if shortlist_walk(place, other) is not None]
        activity_count = sum(other.category != "food" for other in neighbours)
        return len(neighbours), activity_count, place.category != "food", place.review_count

    anchor = max(verified, key=area_rank)
    currency = request.currency or "INR"
    restaurant_query = "local vegetarian restaurants" if normalized_constraints(request) & VEGETARIAN else "local restaurants"
    activities, restaurants = await asyncio.gather(
        search_places(maps, city, "sightseeing", SEARCH_TERMS["sightseeing"], currency, anchor, page_size=12),
        search_places(maps, city, "food", restaurant_query, currency, anchor, page_size=10),
    )
    repaired = []
    reserved = {place.place_id for place in places if place and shortlist_walk(anchor, place) is not None}
    for index, stop in enumerate(draft.stops):
        current = places[index]
        if current and shortlist_walk(anchor, current) is not None:
            repaired.append(replace(current, draft_order=index))
        pool = restaurants if stop.category == "food" else activities
        choices = [
            place for place in pool or []
            if place.place_id not in reserved and shortlist_walk(anchor, place) is not None
        ]
        choices.sort(key=lambda place: (
            place.price is not None if stop.category == "food" else "museum" in place.types,
            place.review_count >= 100,
            place.rating or 0,
            place.review_count,
        ), reverse=True)
        added = 0
        for place in choices:
            reason = "A nearby alternative keeps this part of the outing in the same area."
            if place.category == "food" and place.vegetarian is True:
                reason = "A nearby restaurant with listed vegetarian options fits the meal stop."
            if place.category != "food":
                if "museum" in place.types:
                    place = replace(place, category="museum")
                elif set(place.types) & {"park", "garden", "botanical_garden"}:
                    place = replace(place, category="park")
            if candidate := usable_draft_place(place, stop, request, reason):
                repaired.append(replace(candidate, draft_order=index))
                added += 1
                if added == 2:
                    break
    return repaired, activities is None or restaurants is None


def shortlist_walk(previous: Place, following: Place) -> int | None:
    if previous.source == following.source == "demo":
        return demo_walk(previous, following)
    if previous.location is None or following.location is None:
        return None
    lat1, lon1 = map(radians, previous.location)
    lat2, lon2 = map(radians, following.location)
    haversine = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    metres = 12_742_000 * asin(sqrt(min(1, haversine)))
    if metres <= 1250:
        return ceil(metres / 60) + 5
    return None


async def check_walk(maps: GoogleMaps, previous: Place, following: Place) -> int | None:
    try:
        return await maps.walk(previous, following)
    except ProviderUnavailable:
        return None


def walking_pairs(visits: list[Visit]) -> list[tuple[Place, Place]]:
    return [(a.place, b.place) for a, b in zip(visits, visits[1:])]


async def verify_live_visits(
    visits: list[Visit],
    eligible: list[Place],
    request: PlanRequest,
    intent: Intent,
    maps: GoogleMaps,
    trace: PlannerTrace,
    preferred: tuple[str, ...] = (),
    *,
    drafted: bool = False,
) -> list[Visit]:
    if len(visits) <= 1:
        return visits
    checked: dict[tuple[str, str], int | None] = {}

    async def verify_pairs(pairs: list[tuple[Place, Place]]) -> None:
        durations = await asyncio.gather(*(check_walk(maps, a, b) for a, b in pairs))
        checked.update({(a.place_id, b.place_id): duration for (a, b), duration in zip(pairs, durations)})

    def confirmed_walk(previous: Place, following: Place) -> int | None:
        return checked.get((previous.place_id, following.place_id))

    def estimate_unchecked_walk(previous: Place, following: Place) -> int | None:
        leg = (previous.place_id, following.place_id)
        return checked[leg] if leg in checked else shortlist_walk(previous, following)

    await verify_pairs(walking_pairs(visits))
    confirmed_visits = choose_visits(eligible, request, intent, confirmed_walk, preferred, drafted=drafted)
    if drafted and len(confirmed_visits) < len(visits):
        repaired = choose_visits(eligible, request, intent, estimate_unchecked_walk, preferred, drafted=True)
        missing = [(a, b) for a, b in walking_pairs(repaired) if (a.place_id, b.place_id) not in checked]
        if missing:
            await verify_pairs(missing[:MAX_ROUTE_REPAIRS])
            confirmed_visits = choose_visits(eligible, request, intent, confirmed_walk, preferred, drafted=True)
    confirmed = sum(duration is not None for duration in checked.values())
    trace.add(
        "check_walking_routes",
        f"Confirmed {confirmed} of {len(checked)} walking legs.",
        "ok" if confirmed == len(checked) else "warning",
    )
    return confirmed_visits


async def build_plan(
    request: PlanRequest,
    intent: Intent,
    mode: PlanMode,
    city: City,
    places: list[Place],
    trace: PlannerTrace,
    maps: GoogleMaps | None = None,
    lookup_failed: bool = False,
    preferred: tuple[str, ...] = (),
    *,
    drafted: bool = False,
    starter_draft: ItineraryDraft | None = None,
) -> PlanResult:
    documented, eligible = candidates_for(places, request)
    visits = choose_visits(eligible, request, intent, shortlist_walk, preferred, drafted=drafted)
    walking_changes: set[Category] = set()
    if maps:
        categories_before_check = {visit.place.category for visit in visits}
        visits = await verify_live_visits(visits, eligible, request, intent, maps, trace, preferred, drafted=drafted)
        walking_changes = categories_before_check - {visit.place.category for visit in visits}
    lookup_issue = maps.lookup_issue if maps else None
    if lookup_issue == "places_quota_exhausted":
        trace.add("places_search_limit", "Google Places reached its daily limit. Stopped additional Text Search requests.", "warning")
    reason = lookup_issue or ("lookup_unavailable" if lookup_failed else "sparse_data")
    draft = starter_draft if reason != "sparse_data" else None
    if visits and request.available_time >= 90 and "sightseeing" in intent.activities and all(
        visit.place.category == "food" for visit in visits
    ):
        return starter_plan(request, intent, trace, reason, city, tuple(places), draft=draft)
    if visits:
        if any(visit.place.price is None and visit.place.category != "food" for visit in visits):
            trace.add("check_entry_fees", "Reserved part of the budget for entry fees to confirm.", "warning")
        if any(visit.place.price is None and visit.place.category == "food" for visit in visits):
            trace.add("check_meal_budget", "Set a spending cap for a meal with unlisted prices.", "warning")
        count = len(visits)
        trace.add("build_itinerary", f"Checked hours, budget and walking time for {count} {'stop' if count == 1 else 'stops'}.")
        trade_off = itinerary_trade_off(visits, places, eligible, request, walking_changes, drafted=drafted)
        return Planned(
            plan=render_itinerary(visits, city, request, intent, trade_off),
            mode=mode, trace=trace.steps, fallback_reason=lookup_issue,
        )
    if lookup_issue or lookup_failed or not places or len(documented) < len(places):
        return starter_plan(request, intent, trace, reason, city, tuple(places), draft=draft)
    return show_no_plan(request, documented, eligible, trace)


async def demo_plan(
    request: PlanRequest, intent: Intent, mode: PlanMode, city: City, trace: PlannerTrace,
    reason: StarterReason = "lookup_unavailable",
) -> PlanningRun:
    trace.add("resolve_demo_city", f"Resolved {city.label} using the demo catalogue.")
    activities = [place for place in DEMO_PLACES if place.category != "food"]
    food = [place for place in DEMO_PLACES if place.category == "food"]
    trace.add("find_activities", f"Found {len(activities)} activity in the Bengaluru demo catalogue.")
    trace.add("find_food", f"Found {len(food)} food stop in the Bengaluru demo catalogue.")
    result = await build_plan(request, intent, mode, city, activities + food, trace)
    if isinstance(result, Planned):
        result.fallback_reason = reason
    return PlanningRun(result, intent, mode, city, DEMO_PLACES)


async def generate_plan(request: PlanRequest, providers: Providers, trace: PlannerTrace) -> PlanningRun:
    trace.add("parse_user_preferences", f"Read a {request.available_time}-minute Saturday window.")
    if clarification := validate_constraints(request, trace):
        return PlanningRun(clarification)
    if clarification := clarify_interests(request, trace):
        return PlanningRun(clarification)

    (draft, model_timed_out), cities = await asyncio.gather(
        draft_itinerary(request, providers),
        resolve_city(request, providers),
    )
    intent = rules_intent(request)
    if draft:
        count = len(draft.stops)
        trace.add("draft_itinerary", f"Drafted a route with {count} {'stop' if count == 1 else 'stops'} and suggested visit lengths.")
    else:
        cause = "The draft timed out." if model_timed_out else "A draft was unavailable."
        trace.add("draft_itinerary", f"{cause} Used the built-in planning rules.", "warning")
    demo = demo_city_for(request)
    if cities is None:
        lookup_issue = providers.maps.lookup_issue if providers.maps else None
        reason = lookup_issue or "lookup_unavailable"
        message = "Live city lookup timed out." if reason == "lookup_timeout" else "Live city lookup is unavailable for this request."
        trace.add("resolve_city", message, "warning")
        if draft:
            result = starter_plan(request, intent, trace, reason, draft=draft)
            return PlanningRun(result, intent, starter_draft=draft)
        if demo:
            return await demo_plan(request, intent, "fallback", demo, trace, reason)
        return PlanningRun(starter_plan(request, intent, trace, reason), intent)

    if len(cities) != 1:
        trace.add("resolve_city", "City lookup needs a more specific location.", "warning")
        if not cities and demo:
            return await demo_plan(request, intent, "fallback", demo, trace)
        clarification = NeedsInput(
            field="city",
            question="Which city did you mean? Choose a match or add a state or region.",
            choices=[
                CityChoice(label=city.label, city=city.name, region=city.region, country_code=city.country_code)
                for city in cities[:5]
            ] or None,
            trace=trace.steps,
        )
        return PlanningRun(clarification)

    city = cities[0]
    assert providers.maps is not None
    trace.add("resolve_city", f"Resolved {city.label} with live city lookup.")
    if draft:
        drafted_intent = draft_intent(draft, request)
        places, lookup_failed = await verify_draft_places(providers.maps, city, request, draft, drafted_intent, trace)
        result = await build_plan(
            request, drafted_intent, "ai", city, places, trace, providers.maps, lookup_failed,
            drafted=True, starter_draft=draft,
        )
        if result.status == "planned":
            return PlanningRun(result, drafted_intent, "ai", city, tuple(places), drafted=True)
        if providers.maps.places_quota_exhausted and isinstance(result, StarterPlan):
            return PlanningRun(result, drafted_intent, city=city, starter_draft=draft)
        trace.add("use_fallback_planner", "The drafted route could not be verified. Checked other local listings.", "warning")
    places, lookup_failed = await live_candidates(providers.maps, city, request, intent, trace)
    result = await build_plan(
        request, intent, "fallback", city, places, trace, providers.maps, lookup_failed, starter_draft=draft,
    )
    if isinstance(result, StarterPlan):
        if draft and result.reason != "sparse_data":
            return PlanningRun(result, intent, city=city, starter_draft=draft)
        if demo:
            return await demo_plan(request, intent, "fallback", demo, trace, result.reason)
    if isinstance(result, Planned) and model_timed_out and not result.fallback_reason:
        result.fallback_reason = "model_timeout"
    return PlanningRun(result, intent, city=city, candidates=tuple(places))
