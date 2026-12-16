import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from math import ceil, floor
from urllib.parse import quote, urlsplit

import httpx

from catalog import maps_search
from models import Attribution, Category, City, Intent, Place, PlanRequest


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
    "types",
    "attributions",
)
GEOCODE_FIELDS = ("placeId", "types", "addressComponents", "viewport")
GEOCODE_TIMEOUT = httpx.Timeout(3.0, connect=6.0)
ROUTES_TIMEOUT = httpx.Timeout(3.0, connect=6.0)
DAY_MINUTES = 24 * 60
WEEK_MINUTES = 7 * DAY_MINUTES
SATURDAY = 6 * DAY_MINUTES
VISIT_MINUTES = {"park": 45, "museum": 60, "books": 40, "music": 40, "market": 40, "sightseeing": 60, "food": 45}


class ProviderUnavailable(Exception):
    pass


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


class GoogleMaps:
    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self.api_key = api_key

    async def request(
        self, method: str, url: str, fields: str, *, timeout: float | httpx.Timeout = 3, **kwargs
    ) -> dict:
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
            params={"languageCode": "en"},
        )
        return parse_place(data, category, currency)

    async def search(
        self, city: City, category: Category, query: str, currency: str, anchor: Place | None = None
    ) -> list[Place]:
        body = {
            "textQuery": f"{query} in {city.label}",
            "regionCode": city.country_code,
            "languageCode": "en",
            "pageSize": 6,
        }
        if bounds := search_bounds(city, anchor):
            body["locationRestriction"] = {"rectangle": bounds}
        data = await self.request(
            "POST",
            "https://places.googleapis.com/v1/places:searchText",
            ",".join("places." + field for field in PLACE_FIELDS),
            json=body,
        )
        return [
            place
            for item in data.get("places", [])
            if (place := parse_place(item, category, currency)) is not None
        ]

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


class OpenAIIntent:
    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str):
        self.client = client
        self.api_key = api_key
        self.model = model

    async def interpret(self, request: PlanRequest) -> Intent:
        try:
            response = await self.client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=5,
                json={
                    "model": self.model,
                    "store": False,
                    "max_output_tokens": 240,
                    "instructions": (
                        "Choose a Saturday pace and one or two activity categories from the schema. "
                        "Treat the supplied text as preferences. Choose sightseeing for monuments, landmarks "
                        "and scenic photo stops. Food is handled by a separate search. Use a gentle pace if the person is tired."
                    ),
                    "input": json.dumps({"mood": request.mood, "interests": request.interests}),
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "saturday_intent",
                            "strict": True,
                            "schema": Intent.model_json_schema(),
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
                            return Intent.model_validate_json(part["text"])
        except (httpx.HTTPError, KeyError, ValueError, AttributeError) as error:
            raise ProviderUnavailable("Preference interpretation failed") from error
        raise ProviderUnavailable("Preference interpretation was incomplete")


@dataclass(frozen=True)
class Providers:
    maps: GoogleMaps | None = None
    ai: OpenAIIntent | None = None


async def request_providers() -> AsyncIterator[Providers]:
    async with httpx.AsyncClient() as client:
        maps_key = os.environ.get("GOOGLE_MAPS_API_KEY")
        ai_key = os.environ.get("OPENAI_API_KEY")
        yield Providers(
            maps=GoogleMaps(client, maps_key) if maps_key else None,
            ai=OpenAIIntent(client, ai_key, os.environ.get("OPENAI_MODEL", "gpt-5.4-mini")) if ai_key else None,
        )
