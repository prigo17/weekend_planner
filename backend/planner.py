import re
from collections.abc import Callable
from itertools import permutations

from catalog import DEMO_PLACES, demo_city_for, demo_walk, maps_search
from models import (
    City,
    CityView,
    Intent,
    Itinerary,
    MoneyRange,
    NeedsInput,
    NoPlan,
    Place,
    Planned,
    PlanRequest,
    PlanResult,
    StarterOutline,
    StarterPlan,
    StarterStep,
    Stop,
    TraceStep,
    Visit,
    clock,
)


ACTIVITY_TERMS = {
    "park": ("park", "parks", "walk", "walks", "walking", "nature", "outdoors", "garden"),
    "museum": ("museum", "museums", "art", "culture", "history", "gallery"),
    "books": ("book", "books", "bookshop", "bookshops", "reading", "library"),
    "music": ("music", "records", "concert", "concerts", "vinyl"),
    "market": ("market", "markets", "shopping", "shops"),
    "food": ("food", "coffee", "cafés", "cafe", "cafes", "lunch", "breakfast", "restaurants"),
}
SEARCH_TERMS = {
    "park": "public parks",
    "museum": "museums and art galleries",
    "books": "bookshops",
    "music": "record stores",
    "market": "local markets",
}
VEGETARIAN = {"vegetarian", "veg", "vegetarian food", "vegetarian options"}
QUIET = {"avoid crowded places", "avoid crowds", "prefer quiet places", "low crowds", "quiet"}
WalkTime = Callable[[Place, Place], int | None]


def add_trace(trace: list[TraceStep], step: str, summary: str, status="ok") -> None:
    trace.append(TraceStep(step=step, status=status, summary=summary))


def interest_categories(request: PlanRequest) -> list[str]:
    categories = []
    for interest in request.interests:
        words = set(re.findall(r"\w+", interest.casefold()))
        for category, terms in ACTIVITY_TERMS.items():
            if words.intersection(terms) and category not in categories:
                categories.append(category)
    return categories


def rules_intent(request: PlanRequest) -> Intent:
    mood_words = set(re.findall(r"\w+", request.mood.casefold()))
    if mood_words.intersection({"tired", "quiet", "relax", "relaxed", "gentle", "slow", "calm"}):
        pace = "gentle"
    elif mood_words.intersection({"energetic", "active", "adventurous"}):
        pace = "active"
    else:
        pace = "steady"
    activities = [category for category in interest_categories(request) if category != "food"]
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
) -> list[Visit] | None:
    cursor = request.start
    visits = []
    for place in places:
        minutes_walking = walk(visits[-1].place, place) if visits else 0
        if minutes_walking is None:
            return None
        earliest = cursor + minutes_walking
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
    return documented, eligible


def upper_cost(places: tuple[Place, ...]) -> int:
    return sum(place.price[1] for place in places if place.price is not None)


def rank_schedule(visits: list[Visit], request: PlanRequest, intent: Intent) -> tuple:
    categories = {visit.place.category for visit in visits}
    interests = set(interest_categories(request))
    gentle = intent.pace == "gentle" or bool(normalized_constraints(request) & QUIET)
    return (
        len(categories & interests),
        len(categories.intersection(intent.activities)),
        ("food" in categories and request.available_time >= 90),
        (gentle and visits[0].place.category == "park"),
        -len(visits) if gentle else len(categories),
        -sum(visit.walk for visit in visits),
        -visits[0].start,
        -upper_cost(tuple(visit.place for visit in visits)),
    )


def choose_visits(
    places: list[Place], request: PlanRequest, intent: Intent, walk: WalkTime
) -> list[Visit]:
    best: list[Visit] = []
    best_rank = None
    for count in range(1, min(len(places), 3) + 1):
        for combination in permutations(places, count):
            categories = {place.category for place in combination}
            if len(categories) < count or upper_cost(combination) > request.budget:
                continue
            visits = schedule(combination, request, walk)
            if visits:
                rank = rank_schedule(visits, request, intent)
                if best_rank is None or rank > best_rank:
                    best, best_rank = visits, rank
    return best


def fit_reason(place: Place, intent: Intent, request: PlanRequest) -> str:
    if place.category == "food" and normalized_constraints(request) & VEGETARIAN:
        return "A nearby meal with listed vegetarian options fits your food interest and budget."
    if place.category == "park" and (intent.pace == "gentle" or normalized_constraints(request) & QUIET):
        return "A self-paced outdoor walk suits a lower-energy Saturday and gives you room to take breaks."
    reasons = {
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
    stops = []
    for visit in visits:
        place = visit.place
        assert place.price is not None
        stops.append(
            Stop(
                place_id=place.place_id,
                name=place.name,
                address=place.address,
                maps_url=place.maps_url,
                start_time=clock(visit.start),
                end_time=clock(visit.end),
                walking_minutes_from_previous=visit.walk,
                estimated_cost=MoneyRange(min=place.price[0], max=place.price[1]),
                why_it_fits=fit_reason(place, intent, request),
                source_url=place.source_url,
                attributions=place.attributions,
            )
        )
    matched = {visit.place.category for visit in visits}
    missed = set(interest_categories(request)) - matched
    trade_off = None
    if missed:
        priorities = ", ".join(visit.place.category.replace("park", "walking") for visit in visits)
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
    reason="lookup_unavailable",
    city: City | None = None,
) -> StarterPlan:
    location = city.label if city else ", ".join(
        part for part in (request.city, request.region, request.country_code) if part
    )
    category = intent.activities[0]
    include_food = request.budget > 0 and request.available_time >= 90
    activity_minutes = min(60, request.available_time - 45) if include_food else min(60, request.available_time)
    activity_cap = 0 if category == "park" else request.budget // 3
    activity_end = request.start + activity_minutes
    steps = [
        StarterStep(
            activity=f"Browse {SEARCH_TERMS[category]} nearby",
            start_time=clock(request.start),
            end_time=clock(activity_end),
            spend_cap=activity_cap,
            search_url=maps_search(f"{SEARCH_TERMS[category]} in {location}"),
            why_it_fits="An easy first stop gives you room to choose what feels right on the day.",
            checks=["Confirm Saturday opening hours.", f"Pick a stop within the {request.currency} {activity_cap} cap."],
        ),
    ]
    if include_food:
        vegetarian = bool(normalized_constraints(request) & VEGETARIAN)
        food_query = "vegetarian cafés and restaurants" if vegetarian else "cafés and restaurants"
        meal_start = activity_end + 15
        meal_cap = min(request.budget - activity_cap, request.budget // 2)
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
            )
        )
    add_trace(trace, "build_starter_plan", "Prepared time blocks and suggested spending caps.", "warning")
    return StarterPlan(
        outline=StarterOutline(location=location, currency=request.currency or "INR", steps=steps),
        reason=reason,
        trace=trace,
    )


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


async def generate_plan(request: PlanRequest) -> PlanResult:
    trace: list[TraceStep] = []
    add_trace(trace, "parse_user_preferences", f"Read a {request.available_time}-minute Saturday window.")
    if clarification := validate_constraints(request, trace):
        return clarification

    intent = rules_intent(request)
    add_trace(trace, "interpret_preferences", f"Used the built-in rules to select a {intent.pace} pace.", "warning")
    city = demo_city_for(request)
    if city is None:
        add_trace(trace, "resolve_city", "Live city lookup is unavailable for this request.", "warning")
        return starter_plan(request, intent, trace)

    add_trace(trace, "resolve_city", f"Resolved {city.label} using the demo catalogue.")
    activities = [place for place in DEMO_PLACES if place.category != "food"]
    food = [place for place in DEMO_PLACES if place.category == "food"]
    add_trace(trace, "find_activities", f"Found {len(activities)} activity in the Bengaluru demo catalogue.")
    add_trace(trace, "find_food", f"Found {len(food)} food stop in the Bengaluru demo catalogue.")

    places = activities + food
    documented, eligible = candidates_for(places, request)
    visits = choose_visits(eligible, request, intent, demo_walk)
    if visits:
        add_trace(trace, "build_itinerary", f"Checked hours, estimated costs and walking time for {len(visits)} stops.")
        return Planned(plan=render_itinerary(visits, city, request, intent), mode="fallback", trace=trace)
    if len(documented) < len(places):
        return starter_plan(request, intent, trace, reason="sparse_data", city=city)
    return show_no_plan(request, documented, eligible, trace)
