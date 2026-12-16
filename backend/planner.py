import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import permutations
from math import asin, ceil, cos, radians, sin, sqrt

from catalog import DEMO_PLACES, demo_city_for, demo_walk, maps_search
from models import (
    Category,
    City,
    CityChoice,
    CityView,
    Intent,
    Itinerary,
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
from providers import GoogleMaps, Providers, ProviderUnavailable


ACTIVITY_TERMS = {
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
VEGETARIAN = {"vegetarian", "veg", "vegetarian food", "vegetarian options"}
QUIET = {"avoid crowded places", "avoid crowds", "prefer quiet places", "low crowds", "quiet"}
LUNCH_START = 12 * 60
WalkTime = Callable[[Place, Place], int | None]


@dataclass(frozen=True)
class PlanningRun:
    result: PlanResult
    intent: Intent | None = None
    mode: PlanMode = "fallback"
    city: City | None = None
    candidates: tuple[Place, ...] = ()


def add_trace(trace: list[TraceStep], step: str, summary: str, status="ok") -> None:
    trace.append(TraceStep(step=step, status=status, summary=summary))


def interest_categories(request: PlanRequest) -> list[str]:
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


def validate_constraints(request: PlanRequest, trace: list[TraceStep]) -> NeedsInput | None:
    unsupported = sorted(normalized_constraints(request) - VEGETARIAN - QUIET)
    if unsupported:
        add_trace(trace, "validate_constraints", "One constraint needs clarification.", "warning")
        return NeedsInput(
            field="constraints",
            question=f"How should we handle “{unsupported[0]}”? The planner can check vegetarian options and prefer quieter stops. Edit the constraint to continue.",
            trace=trace,
        )
    return None


def schedule(
    places: tuple[Place, ...],
    request: PlanRequest,
    walk: WalkTime,
    *,
    lunch: bool,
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
            end = start + visit_minutes
            if end <= min(request.end, closes) and (not visits or start - earliest <= 45):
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
            if place.category == "sightseeing"
            and place.price is None
            and place.saturday_hours
            and place.currency == request.currency
        )
    return documented, eligible


def upper_cost(places: tuple[Place, ...]) -> int:
    return sum(place.price[1] for place in places if place.price is not None)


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
) -> list[Visit]:
    best: list[Visit] = []
    best_rank = None
    interests = set(interest_categories(request))
    gentle = intent.pace == "gentle" or bool(normalized_constraints(request) & QUIET)
    lunch = requests_lunch(request)
    prefer_meal = request.available_time >= 90
    sightseeing = "sightseeing" in intent.activities
    for count in range(1, min(len(places), 3) + 1):
        for combination in permutations(places, count):
            categories = [place.category for place in combination]
            landmarks = categories.count("sightseeing")
            distinct_stops = len(set(categories))
            if sightseeing and landmarks == 2:
                distinct_stops += 1
            if distinct_stops < count:
                continue
            if landmarks and "food" in categories and categories[-1] != "food":
                continue
            unpriced = sum(place.price is None for place in combination)
            if upper_cost(combination) + unpriced > request.budget:
                continue
            visits = schedule(combination, request, walk, lunch=lunch)
            if visits:
                rank = rank_schedule(visits, interests, intent, gentle, prefer_meal)
                if sightseeing:
                    rank = (landmarks > 0 and "food" in categories, landmarks, -unpriced, *rank)
                if preferred:
                    retained = tuple(place.place_id for place in combination if place.place_id in preferred)
                    same_order = retained == tuple(place_id for place_id in preferred if place_id in retained)
                    rank = (len(retained), same_order, *rank)
                if best_rank is None or rank > best_rank:
                    best, best_rank = visits, rank
    return best


def fit_reason(place: Place, intent: Intent, request: PlanRequest) -> str:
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


def render_itinerary(
    visits: list[Visit], city: City, request: PlanRequest, intent: Intent
) -> Itinerary:
    known_maximum = upper_cost(tuple(visit.place for visit in visits))
    unpriced = sum(visit.place.price is None for visit in visits)
    entry_fee_cap = (request.budget - known_maximum) // unpriced if unpriced else None
    stops = []
    for visit in visits:
        place = visit.place
        price = place.price
        reason = fit_reason(place, intent, request)
        if price is None:
            assert entry_fee_cap is not None
            price = (0, entry_fee_cap)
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
                entry_fee_cap=entry_fee_cap if place.price is None else None,
                why_it_fits=reason,
                source_url=place.source_url,
                attributions=place.attributions,
            )
        )
    matched = {visit.place.category for visit in visits}
    missed = set(interest_categories(request)) - matched
    trade_off = None
    if missed:
        priorities = " and ".join(dict.fromkeys(visit.place.category.replace("park", "walking") for visit in visits))
        trade_off = f"This route prioritises {priorities} for the available budget and time."
    return Itinerary(
        city=CityView(name=city.name, region=city.region, country_code=city.country_code),
        currency=request.currency or "INR",
        source=city.source,
        duration_minutes=visits[-1].end - visits[0].start,
        estimated_cost=MoneyRange(
            min=sum(stop.estimated_cost.min for stop in stops),
            max=sum(stop.estimated_cost.max for stop in stops),
        ),
        stops=stops,
        trade_off=trade_off,
    )


def starter_plan(
    request: PlanRequest,
    intent: Intent,
    trace: list[TraceStep],
    reason: StarterReason = "lookup_unavailable",
    city: City | None = None,
    suggestions: tuple[Place, ...] = (),
) -> StarterPlan:
    location = city.label if city else ", ".join(
        part for part in (request.city, request.region, request.country_code) if part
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
    add_trace(trace, "build_starter_plan", "Prepared time blocks and suggested spending caps.", "warning")
    return StarterPlan(
        outline=StarterOutline(location=location, currency=request.currency or "INR", steps=steps),
        reason=reason,
        trace=trace,
    )


def suggested_place(place: Place | None) -> SuggestedPlace | None:
    if place:
        return SuggestedPlace(name=place.name, maps_url=place.maps_url, attributions=place.attributions)
    return None


def show_no_plan(
    request: PlanRequest, documented: list[Place], eligible: list[Place], trace: list[TraceStep]
) -> NoPlan:
    add_trace(trace, "build_itinerary", "Checked costs, Saturday hours and travel. No complete stop fits.", "warning")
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
    return NoPlan(field=field, message=message, next_step=next_step, trace=trace)


async def interpret_preferences(request: PlanRequest, providers: Providers) -> tuple[Intent, PlanMode]:
    if providers.ai:
        try:
            intent = await providers.ai.interpret(request)
            if "sightseeing" in interest_categories(request):
                activities = list(dict.fromkeys(["sightseeing", *intent.activities]))[:2]
                intent = intent.model_copy(update={"activities": activities})
            return intent, "ai"
        except ProviderUnavailable:
            pass
    return rules_intent(request), "fallback"


async def resolve_city(request: PlanRequest, providers: Providers) -> list[City] | None:
    if providers.maps:
        try:
            return await providers.maps.cities(request)
        except ProviderUnavailable:
            pass
    return None


async def search_places(
    maps: GoogleMaps, city: City, category: Category, query: str, currency: str, anchor: Place | None = None
) -> list[Place] | None:
    try:
        return await maps.search(city, category, query, currency, anchor)
    except ProviderUnavailable:
        return None


async def live_candidates(
    maps: GoogleMaps, city: City, request: PlanRequest, intent: Intent, trace: list[TraceStep]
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
    add_trace(trace, "find_activities", activity_summary, "warning" if activities_failed else "ok")
    food = []
    food_failed = False
    if request.budget > 0 and (
        request.available_time >= 90 or "food" in interest_categories(request) or requests_lunch(request)
    ):
        query = "vegetarian restaurants" if normalized_constraints(request) & VEGETARIAN else "cafés and restaurants"
        _, eligible_activities = candidates_for(activities, request)
        eligible_activities.sort(key=lambda place: place.category != "sightseeing")
        anchor = next((place for place in eligible_activities + activities if place.location), None)
        food = await search_places(maps, city, "food", query, currency, anchor)
        food_failed = food is None
        summary = "The food search was unavailable." if food_failed else f"Found {len(food)} food listings."
        add_trace(trace, "find_food", summary, "warning" if food_failed else "ok")
    unique = {place.place_id: place for place in activities + (food or [])}
    return list(unique.values()), activities_failed or food_failed


def shortlist_walk(previous: Place, following: Place) -> int | None:
    if previous.source == following.source == "demo":
        return demo_walk(previous, following)
    if previous.location is None or following.location is None:
        return None
    lat1, lon1 = map(radians, previous.location)
    lat2, lon2 = map(radians, following.location)
    haversine = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    metres = 12_742_000 * asin(sqrt(min(1, haversine)))
    if metres <= 1000:
        return ceil(metres / 60) + 5
    return None


async def check_walk(maps: GoogleMaps, previous: Place, following: Place) -> int | None:
    try:
        return await maps.walk(previous, following)
    except ProviderUnavailable:
        return None


async def verify_live_visits(
    visits: list[Visit],
    eligible: list[Place],
    request: PlanRequest,
    intent: Intent,
    maps: GoogleMaps,
    trace: list[TraceStep],
    preferred: tuple[str, ...] = (),
) -> list[Visit]:
    if len(visits) <= 1:
        return visits
    pairs = [(a.place, b.place) for a, b in zip(visits, visits[1:])]
    durations = await asyncio.gather(*(check_walk(maps, a, b) for a, b in pairs))
    confirmed = {
        (a.place_id, b.place_id): duration
        for (a, b), duration in zip(pairs, durations)
        if duration is not None
    }
    add_trace(
        trace,
        "check_walking_routes",
        f"Confirmed {len(confirmed)} of {len(pairs)} walking legs.",
        "ok" if len(confirmed) == len(pairs) else "warning",
    )

    def confirmed_walk(previous: Place, following: Place) -> int | None:
        return confirmed.get((previous.place_id, following.place_id))

    return choose_visits(eligible, request, intent, confirmed_walk, preferred)


async def build_plan(
    request: PlanRequest,
    intent: Intent,
    mode: PlanMode,
    city: City,
    places: list[Place],
    trace: list[TraceStep],
    maps: GoogleMaps | None = None,
    lookup_failed: bool = False,
    preferred: tuple[str, ...] = (),
) -> PlanResult:
    documented, eligible = candidates_for(places, request)
    visits = choose_visits(eligible, request, intent, shortlist_walk, preferred)
    if maps:
        visits = await verify_live_visits(visits, eligible, request, intent, maps, trace, preferred)
    if visits and request.available_time >= 90 and "sightseeing" in intent.activities and all(
        visit.place.category == "food" for visit in visits
    ):
        reason = "lookup_unavailable" if lookup_failed else "sparse_data"
        return starter_plan(request, intent, trace, reason, city, tuple(places))
    if visits:
        if any(visit.place.price is None for visit in visits):
            add_trace(trace, "check_entry_fees", "Reserved part of the budget for entry fees to confirm.", "warning")
        count = len(visits)
        add_trace(trace, "build_itinerary", f"Checked hours, budget and walking time for {count} {'stop' if count == 1 else 'stops'}.")
        return Planned(plan=render_itinerary(visits, city, request, intent), mode=mode, trace=trace)
    if lookup_failed or not places or len(documented) < len(places):
        reason = "lookup_unavailable" if lookup_failed else "sparse_data"
        return starter_plan(request, intent, trace, reason, city, tuple(places))
    return show_no_plan(request, documented, eligible, trace)


async def demo_plan(
    request: PlanRequest, intent: Intent, mode: PlanMode, city: City, trace: list[TraceStep]
) -> PlanningRun:
    add_trace(trace, "resolve_demo_city", f"Resolved {city.label} using the demo catalogue.")
    activities = [place for place in DEMO_PLACES if place.category != "food"]
    food = [place for place in DEMO_PLACES if place.category == "food"]
    add_trace(trace, "find_activities", f"Found {len(activities)} activity in the Bengaluru demo catalogue.")
    add_trace(trace, "find_food", f"Found {len(food)} food stop in the Bengaluru demo catalogue.")
    result = await build_plan(request, intent, mode, city, activities + food, trace)
    return PlanningRun(result, intent, mode, city, DEMO_PLACES)


async def generate_plan(request: PlanRequest, providers: Providers) -> PlanningRun:
    trace: list[TraceStep] = []
    add_trace(trace, "parse_user_preferences", f"Read a {request.available_time}-minute Saturday window.")
    if clarification := validate_constraints(request, trace):
        return PlanningRun(clarification)

    (intent, mode), cities = await asyncio.gather(
        interpret_preferences(request, providers),
        resolve_city(request, providers),
    )
    method = "the model" if mode == "ai" else "the built-in rules"
    add_trace(trace, "interpret_preferences", f"Used {method} to select the {intent.pace} pace.", "ok" if mode == "ai" else "warning")
    demo = demo_city_for(request)
    if cities is None:
        add_trace(trace, "resolve_city", "Live city lookup is unavailable for this request.", "warning")
        if demo:
            return await demo_plan(request, intent, mode, demo, trace)
        return PlanningRun(starter_plan(request, intent, trace), intent, mode)

    if len(cities) != 1:
        add_trace(trace, "resolve_city", "City lookup needs a more specific location.", "warning")
        if not cities and demo:
            return await demo_plan(request, intent, mode, demo, trace)
        clarification = NeedsInput(
            field="city",
            question="Which city did you mean? Choose a match or add a state or region.",
            choices=[
                CityChoice(label=city.label, city=city.name, region=city.region, country_code=city.country_code)
                for city in cities[:5]
            ] or None,
            trace=trace,
        )
        return PlanningRun(clarification)

    city = cities[0]
    assert providers.maps is not None
    add_trace(trace, "resolve_city", f"Resolved {city.label} with live city lookup.")
    places, lookup_failed = await live_candidates(providers.maps, city, request, intent, trace)
    result = await build_plan(request, intent, mode, city, places, trace, providers.maps, lookup_failed)
    if result.status == "starter_plan" and demo:
        return await demo_plan(request, intent, mode, demo, trace)
    return PlanningRun(result, intent, mode, city, tuple(places))
