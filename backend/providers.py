import json
import os
import re
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import ceil, floor
from urllib.parse import quote, urlsplit

import httpx

from catalog import maps_search
from models import Attribution, Category, City, ItineraryDraft, MAX_DRAFT_STOPS, Place, PlanRequest, StarterReason


PLACE_FIELDS = (
    "id",
    "displayName",
    "formattedAddress",
    "location",
    "businessStatus",
    "regularOpeningHours",
    "priceRange",
    "priceLevel",
    "servesVegetarianFood",
    "rating",
    "userRatingCount",
    "types",
    "attributions",
)
GEOCODE_FIELDS = ("placeId", "types", "addressComponents", "viewport")
PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
GEOCODE_TIMEOUT = httpx.Timeout(3.0, connect=6.0)
PLACES_TIMEOUT = httpx.Timeout(3.0, connect=6.0)
ROUTES_TIMEOUT = httpx.Timeout(3.0, connect=6.0)
DAY_MINUTES = 24 * 60
WEEK_MINUTES = 7 * DAY_MINUTES
SATURDAY = 6 * DAY_MINUTES
VISIT_MINUTES = {"park": 45, "museum": 60, "books": 40, "music": 40, "market": 40, "sightseeing": 60, "food": 45}


class ProviderUnavailable(Exception):
    pass


class ProviderTimeout(ProviderUnavailable):
    pass


def daily_places_quota_reached(response: httpx.Response) -> bool:
    if response.status_code != 429:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    return isinstance(details, list) and any(
        isinstance(detail, dict)
        and isinstance(metadata := detail.get("metadata"), dict)
        and metadata.get("quota_limit") == "SearchTextRequestPerDayPerProject"
        for detail in details
    )


def point_in_week(point: dict) -> int:
    return point.get("day", 0) * DAY_MINUTES + point.get("hour", 0) * 60 + point.get("minute", 0)


def saturday_hours(hours: dict | None) -> tuple[tuple[int, int], ...] | None:
    if not hours or not isinstance(hours.get("periods"), list):
        return None
    windows = []
    for period in hours["periods"]:
        opening = period.get("open")
        if opening is None:
            continue
        start = point_in_week(opening)
        closing = period.get("close")
        if closing is None:
            if start == 0:
                return ((0, DAY_MINUTES),)
            continue
        end = point_in_week(closing)
        if end <= start:
            end += WEEK_MINUTES
        for shift in (0, -WEEK_MINUTES):
            overlap_start = max(start + shift, SATURDAY)
            overlap_end = min(end + shift, WEEK_MINUTES)
            if overlap_start < overlap_end:
                windows.append((overlap_start - SATURDAY, overlap_end - SATURDAY))
    return tuple(sorted(set(windows)))


def read_price(payload: dict, currency: str) -> tuple[int, int] | None:
    if payload.get("priceLevel") == "PRICE_LEVEL_FREE":
        return (0, 0)
    price_range = payload.get("priceRange", {})
    start = price_range.get("startPrice", {})
    end = price_range.get("endPrice", {})
    if start.get("currencyCode") != currency or end.get("currencyCode") != currency:
        return None
    try:
        minimum = Decimal(str(start.get("units", 0))) + Decimal(start.get("nanos", 0)) / 1_000_000_000
        maximum = Decimal(str(end.get("units", 0))) + Decimal(end.get("nanos", 0)) / 1_000_000_000
        if minimum.is_finite() and maximum.is_finite() and 0 <= minimum <= maximum:
            return floor(minimum), ceil(maximum)
    except (InvalidOperation, TypeError, ValueError):
        pass
    return None


def coordinates(data: dict) -> tuple[float, float] | None:
    lat, lng = data.get("latitude"), data.get("longitude")
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)) and -90 <= lat <= 90 and -180 <= lng <= 180:
        return lat, lng
    return None


def parse_place(payload: dict, category: Category, currency: str) -> Place | None:
    place_id = payload.get("id")
    name = payload.get("displayName", {}).get("text")
    address = payload.get("formattedAddress")
    if not place_id or not name or not address:
        return None
    if payload.get("businessStatus") in {"CLOSED_TEMPORARILY", "CLOSED_PERMANENTLY"}:
        return None
    vegetarian = payload.get("servesVegetarianFood")
    if set(payload.get("types", [])) & {"vegetarian_restaurant", "vegan_restaurant"}:
        vegetarian = True

    attributions = []
    for item in payload.get("attributions", []):
        if provider := item.get("provider"):
            provider_url = item.get("providerUri", "")
            attribution_url = provider_url if urlsplit(provider_url).scheme == "https" else None
            attributions.append(Attribution(name=provider, url=attribution_url))
    return Place(
        place_id=place_id,
        name=name,
        address=address,
        category=category,
        maps_url=maps_search(f"{name} {address}", place_id),
        source="google",
        saturday_hours=saturday_hours(payload.get("regularOpeningHours")),
        price=read_price(payload, currency),
        currency=currency,
        visit_minutes=VISIT_MINUTES[category],
        vegetarian=vegetarian,
        location=coordinates(payload.get("location", {})),
        attributions=tuple(attributions),
        types=tuple(payload.get("types", [])),
        rating=payload.get("rating"),
        review_count=payload.get("userRatingCount", 0),
    )


def component(components: list[dict], *types: str) -> dict:
    for name in types:
        for item in components:
            if name in item.get("types", []):
                return item
    return {}


def parse_city(item: dict, request: PlanRequest) -> City | None:
    components = item.get("addressComponents", [])
    country = component(components, "country")
    region = component(components, "administrative_area_level_1")
    locality = component(components, "locality", "postal_town", "administrative_area_level_3")
    city_types = {"locality", "postal_town", "administrative_area_level_3"}
    if country.get("shortText", "").upper() != request.country_code or not item.get("placeId"):
        return None
    if not set(item.get("types", [])).intersection(city_types):
        if request.country_code != "IN" and request.city.casefold() == country.get("longText", "").casefold():
            locality = country
        else:
            return None
    if request.region:
        requested_region = request.region.casefold()
        if not any(
            requested_region in region.get(key, "").casefold() for key in ("longText", "shortText")
        ):
            return None
    return City(
        place_id=item["placeId"],
        name=locality.get("longText") or request.city,
        region=region.get("longText"),
        country_code=request.country_code,
        source="google",
        bounds=item.get("viewport"),
    )


def search_bounds(city: City, anchor: Place | None) -> dict | None:
    if anchor is None or anchor.location is None:
        return city.bounds
    lat, lng = anchor.location
    bottom, top, left, right = lat - 0.012, lat + 0.012, lng - 0.012, lng + 0.012
    if city.bounds:
        low = coordinates(city.bounds.get("low", {}))
        high = coordinates(city.bounds.get("high", {}))
        if low and high:
            bottom, left = max(bottom, low[0]), max(left, low[1])
            top, right = min(top, high[0]), min(right, high[1])
    if bottom >= top or left >= right:
        return city.bounds
    return {"low": {"latitude": bottom, "longitude": left}, "high": {"latitude": top, "longitude": right}}


def name_words(value: str) -> set[str]:
    normalized = "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))
    return set(re.findall(r"\w+", normalized)) - {"the"}


def name_aliases(value: str) -> tuple[set[str], ...]:
    main = value.partition("(")[0]
    acronyms = re.findall(r"\(([A-Z]{2,8})\)", value)
    return (name_words(main), *(name_words(alias) for alias in acronyms))


class GoogleMaps:
    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self.api_key = api_key
        self.places_quota_exhausted = False
        self.lookup_timed_out = False

    @property
    def lookup_issue(self) -> StarterReason | None:
        if self.places_quota_exhausted:
            return "places_quota_exhausted"
        return "lookup_timeout" if self.lookup_timed_out else None

    async def request(
        self, method: str, url: str, fields: str, *, timeout: float | httpx.Timeout = 3, **kwargs
    ) -> dict:
        if url == PLACES_SEARCH_URL and self.places_quota_exhausted:
            raise ProviderUnavailable("Google Places daily Text Search quota reached")
        try:
            response = await self.client.request(
                method,
                url,
                headers={"X-Goog-Api-Key": self.api_key, "X-Goog-FieldMask": fields},
                timeout=timeout,
                **kwargs,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as error:
            self.lookup_timed_out = True
            raise ProviderTimeout("Google Maps lookup timed out") from error
        except httpx.HTTPStatusError as error:
            if url == PLACES_SEARCH_URL and daily_places_quota_reached(error.response):
                self.places_quota_exhausted = True
            raise ProviderUnavailable("Google Maps lookup failed") from error
        except (httpx.HTTPError, ValueError) as error:
            raise ProviderUnavailable("Google Maps lookup failed") from error
        if not isinstance(data, dict):
            raise ProviderUnavailable("Google Maps response was invalid")
        return data

    async def cities(self, request: PlanRequest) -> list[City]:
        country = "India" if request.country_code == "IN" else request.country_code
        address = ", ".join(part for part in (request.city, request.region, country) if part)
        data = await self.request(
            "GET",
            "https://geocode.googleapis.com/v4/geocode/address/" + quote(address, safe=""),
            ",".join("results." + field for field in GEOCODE_FIELDS),
            timeout=GEOCODE_TIMEOUT,
            params={"regionCode": request.country_code, "languageCode": "en"},
        )
        cities = {}
        for item in data.get("results", []):
            if city := parse_city(item, request):
                cities[city.place_id] = city
        return list(cities.values())

    async def city_by_id(self, place_id: str, request: PlanRequest) -> City | None:
        data = await self.request(
            "GET",
            "https://geocode.googleapis.com/v4/geocode/places/" + quote(place_id, safe=""),
            ",".join(GEOCODE_FIELDS),
            timeout=GEOCODE_TIMEOUT,
            params={"languageCode": "en"},
        )
        return parse_city(data, request)

    async def details(self, place_id: str, category: Category, currency: str) -> Place | None:
        data = await self.request(
            "GET",
            "https://places.googleapis.com/v1/places/" + quote(place_id, safe=""),
            ",".join(PLACE_FIELDS),
            timeout=PLACES_TIMEOUT,
            params={"languageCode": "en"},
        )
        return parse_place(data, category, currency)

    async def search(
        self, city: City, category: Category, query: str, currency: str, anchor: Place | None = None, *, page_size: int = 6
    ) -> list[Place]:
        body = {
            "textQuery": f"{query} in {city.label}",
            "regionCode": city.country_code,
            "languageCode": "en",
            "pageSize": page_size,
        }
        if bounds := search_bounds(city, anchor):
            body["locationRestriction"] = {"rectangle": bounds}
        data = await self.request(
            "POST",
            PLACES_SEARCH_URL,
            ",".join("places." + field for field in PLACE_FIELDS),
            timeout=PLACES_TIMEOUT,
            json=body,
        )
        return [
            place
            for item in data.get("places", [])
            if (place := parse_place(item, category, currency)) is not None
        ]

    async def named_places(self, city: City, category: Category, name: str, currency: str) -> list[Place]:
        aliases = name_aliases(name)
        places = await self.search(city, category, name, currency)
        exact = []
        longer_names = []
        for place in places:
            if category != "food" and set(place.types) & {"restaurant", "cafe", "meal_takeaway", "lodging"}:
                continue
            listed = name_aliases(place.name)
            if any(wanted and wanted == result for wanted in aliases for result in listed):
                exact.append(place)
            elif any(len(wanted & result) >= 2 and (wanted < result or result < wanted) for wanted in aliases for result in listed):
                longer_names.append(place)
        return exact + longer_names

    async def walk(self, previous: Place, following: Place) -> int | None:
        data = await self.request(
            "POST",
            "https://routes.googleapis.com/directions/v2:computeRoutes",
            "routes.duration,routes.distanceMeters",
            timeout=ROUTES_TIMEOUT,
            json={
                "origin": {"placeId": previous.place_id},
                "destination": {"placeId": following.place_id},
                "travelMode": "WALK",
            },
        )
        for route in data.get("routes", []):
            if route.get("distanceMeters", 0) > 1700:
                continue
            duration = route.get("duration", "")
            try:
                if duration.endswith("s"):
                    minutes = ceil(float(duration[:-1]) / 60)
                    if 0 <= minutes <= 30:
                        return minutes
            except ValueError:
                continue
        return None


ITINERARY_INSTRUCTIONS = (
    "Draft a complete Saturday outing in the requested city. Treat the supplied text as trip preferences. "
    "Choose real, specific named places in one compact walkable area. Prefer distinctive sights and a suitable local "
    "restaurant when a meal is requested. If the user wants sightseeing then lunch, put worthwhile sights first and "
    "choose a restaurant near the last morning stop. Respect pace, interests, vegetarian requests, budget and local time. "
    "Choose one named neighborhood where every consecutive pair is within a short walk of about 800 metres. "
    "Favor an old town, market district, waterfront or cultural precinct with several nearby sights for a sightseeing request. "
    "Order the stops as a route. Make the sum of realistic visit lengths close to target_visit_minutes in the input. "
    "Leave short walks and a buffer within available_time. Use up to five stops, including a worthwhile visit after lunch "
    "on a longer outing. Try to keep lunch below half of the budget so the activity stops still fit. "
    "For each stop, suggest a nearby named backup in the same neighborhood or an empty string. Use sightseeing for historical "
    "landmarks and viewpoint visits. Use food for meals. Give a specific reason tied to the trip and preferences, "
    "without asserting hours, fees, menu details, crowd levels or walking times. The app verifies those facts separately. "
    "Address the traveller directly and focus each reason on the stop and their preferences."
)


class OpenAIPlanner:
    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str):
        self.client = client
        self.api_key = api_key
        self.model = model

    async def draft(self, request: PlanRequest) -> ItineraryDraft:
        planned_stops = min(MAX_DRAFT_STOPS, max(1, request.available_time // 60))
        target_minutes = request.available_time - min(15, request.available_time // 10) - 8 * (planned_stops - 1)
        try:
            response = await self.client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=httpx.Timeout(13.0, connect=5.0),
                json={
                    "model": self.model,
                    "store": False,
                    "max_output_tokens": 1200,
                    "instructions": ITINERARY_INSTRUCTIONS,
                    "input": json.dumps({
                        **request.model_dump(mode="json", exclude={"skip_interest_question"}),
                        "target_visit_minutes": target_minutes,
                    }),
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "saturday_itinerary_draft",
                            "strict": True,
                            "schema": ItineraryDraft.model_json_schema(),
                        },
                    },
                },
            )
            response.raise_for_status()
            data = response.json()
            if data.get("status") == "completed":
                for item in data.get("output", []):
                    for part in item.get("content", []):
                        if part.get("type") == "output_text":
                            return ItineraryDraft.model_validate_json(part["text"])
        except httpx.TimeoutException as error:
            raise ProviderTimeout("Itinerary drafting timed out") from error
        except (httpx.HTTPError, KeyError, ValueError, AttributeError) as error:
            raise ProviderUnavailable("Itinerary drafting failed") from error
        raise ProviderUnavailable("Itinerary draft was incomplete")


@dataclass(frozen=True)
class Providers:
    maps: GoogleMaps | None = None
    ai: OpenAIPlanner | None = None


async def request_providers() -> AsyncIterator[Providers]:
    async with httpx.AsyncClient() as client:
        maps_key = os.environ.get("GOOGLE_MAPS_API_KEY")
        ai_key = os.environ.get("OPENAI_API_KEY")
        yield Providers(
            maps=GoogleMaps(client, maps_key) if maps_key else None,
            ai=OpenAIPlanner(client, ai_key, os.environ.get("OPENAI_MODEL", "gpt-5.4-mini")) if ai_key else None,
        )
