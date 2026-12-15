import asyncio
import base64
import binascii
import hmac
import os
import secrets
from time import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from catalog import DEMO_PLACES, demo_city_for
from models import (
    Budget,
    Category,
    Intent,
    Place,
    Planned,
    PlanMode,
    PlanRequest,
    PlanResult,
    Source,
    StarterPlan,
    StarterReason,
    TraceStep,
)
from planner import (
    SEARCH_TERMS,
    VEGETARIAN,
    PlanningRun,
    add_trace,
    build_plan,
    candidates_for,
    choose_visits,
    normalized_constraints,
    rules_intent,
    search_places,
    shortlist_walk,
    starter_plan,
)
from providers import GoogleMaps, Providers, ProviderUnavailable


TOKEN_LIFETIME_SECONDS = 15 * 60
_LOCAL_SIGNING_KEY = secrets.token_bytes(32)
Minutes = Annotated[int, Field(strict=True)]


class PlanChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    budget: Budget | None = None
    available_time: Minutes | str | None = None
    start_time: str | None = None

    @field_validator("budget", "available_time", "start_time", mode="before")
    @classmethod
    def reject_null_edits(cls, value):
        if value is None:
            raise ValueError("Enter a value to change this field.")
        return value

    @model_validator(mode="after")
    def require_edit(self):
        if not self.model_fields_set:
            raise ValueError("Enter at least one budget or time edit.")
        return self


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision_token: Annotated[str, Field(min_length=1, max_length=32768)]
    changes: PlanChanges


class PlaceReference(BaseModel):
    place_id: str
    category: Category


class RevisionContext(BaseModel):
    version: Literal[1] = 1
    expires_at: int
    request: PlanRequest
    intent: Intent | None
    mode: PlanMode
    result_type: Literal["planned", "starter_plan"]
    starter_reason: StarterReason | None = None
    city_id: str | None = None
    source: Source | None = None
    selected: list[PlaceReference] = Field(default_factory=list, max_length=3)
    alternatives: list[PlaceReference] = Field(default_factory=list, max_length=6)


class InvalidRevision(Exception):
    pass


class ExpiredRevision(Exception):
    pass


def signing_key() -> bytes:
    configured = os.environ.get("REVISION_TOKEN_SECRET")
    if configured:
        key = configured.encode()
        if len(key) < 32:
            raise RuntimeError("The configured revision signing key is too short")
        return key
    return _LOCAL_SIGNING_KEY


def base64url(value: bytes) -> bytes:
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def sign(payload: bytes) -> bytes:
    return base64url(hmac.digest(signing_key(), payload, "sha256"))


def restore(token: str) -> RevisionContext:
    payload, separator, signature = token.partition(".")
    if not separator or not payload or not signature:
        raise InvalidRevision()
    try:
        encoded = payload.encode("ascii")
        if not hmac.compare_digest(sign(encoded), signature.encode("ascii")):
            raise InvalidRevision()
        data = base64.urlsafe_b64decode(encoded + b"=" * (-len(encoded) % 4))
        context = RevisionContext.model_validate_json(data)
    except (UnicodeEncodeError, binascii.Error, ValidationError) as error:
        raise InvalidRevision() from error
    if context.expires_at <= int(time()):
        raise ExpiredRevision()
    return context


def merge(context: RevisionContext, changes: PlanChanges) -> PlanRequest:
    inputs = context.request.model_dump()
    inputs.update(changes.model_dump(exclude_unset=True))
    return PlanRequest.model_validate(inputs)


def add_revision_token(run: PlanningRun, request: PlanRequest) -> PlanResult:
    result = run.result
    if not isinstance(result, (Planned, StarterPlan)):
        return result
    candidates = {place.place_id: place for place in run.candidates}
    selected = []
    if isinstance(result, Planned):
        for stop in result.plan.stops:
            if place := candidates.get(stop.place_id):
                selected.append(PlaceReference(place_id=place.place_id, category=place.category))
    alternatives = [
        PlaceReference(place_id=place.place_id, category=place.category)
        for place in candidates.values()
        if place.place_id not in {reference.place_id for reference in selected}
    ][:6]
    context = RevisionContext(
        expires_at=int(time()) + TOKEN_LIFETIME_SECONDS,
        request=request,
        intent=run.intent,
        mode=run.mode,
        result_type=result.status,
        starter_reason=result.reason if isinstance(result, StarterPlan) else None,
        city_id=run.city.place_id if run.city else None,
        source=run.city.source if run.city else None,
        selected=selected,
        alternatives=alternatives,
    )
    payload = base64url(context.model_dump_json().encode())
    result.revision_token = (payload + b"." + sign(payload)).decode("ascii")
    return result


def retains_eligible_stop(
    places: list[Place], request: PlanRequest, intent: Intent, preferred: tuple[str, ...]
) -> bool:
    _, eligible = candidates_for(places, request)
    return bool(choose_visits(eligible, request, intent, shortlist_walk, preferred))


async def refresh_places(
    maps: GoogleMaps, references: list[PlaceReference], currency: str
) -> tuple[list[Place], bool]:
    async def fetch(reference: PlaceReference):
        try:
            return await maps.details(reference.place_id, reference.category, currency)
        except ProviderUnavailable:
            return None

    refreshed = await asyncio.gather(*(fetch(reference) for reference in references))
    return [place for place in refreshed if place is not None], any(place is None for place in refreshed)


async def refresh_city(maps: GoogleMaps, city_id: str, request: PlanRequest):
    try:
        return await maps.city_by_id(city_id, request)
    except ProviderUnavailable:
        return None


def rebuild_starter(
    request: PlanRequest, context: RevisionContext, intent: Intent, trace: list[TraceStep]
) -> PlanningRun:
    reason = context.starter_reason or "lookup_unavailable"
    result = starter_plan(request, intent, trace, reason)
    return PlanningRun(result, intent, context.mode)


async def revise_plan(request: PlanRequest, context: RevisionContext, providers: Providers) -> PlanningRun:
    trace: list[TraceStep] = []
    intent = context.intent or rules_intent(request)
    preferred = tuple(reference.place_id for reference in context.selected)
    add_trace(
        trace,
        "restore_revision_context",
        "Reused the existing city context, preferences and saved stop IDs for the budget or time edit.",
    )

    if context.result_type == "starter_plan":
        return rebuild_starter(request, context, intent, trace)

    if context.source == "demo":
        demo = demo_city_for(request)
        if demo:
            selected = [place for place in DEMO_PLACES if place.place_id in preferred]
            candidates = selected if retains_eligible_stop(selected, request, intent, preferred) else list(DEMO_PLACES)
            add_trace(trace, "refresh_saved_stops", "Rechecked the saved stops against the Bengaluru demo catalogue.")
            result = await build_plan(request, intent, context.mode, demo, candidates, trace, preferred=preferred)
            return PlanningRun(result, intent, context.mode, demo, DEMO_PLACES)

    maps = providers.maps
    if not maps or not context.city_id:
        add_trace(trace, "refresh_saved_stops", "Live place lookup is unavailable for this revision.", "warning")
        return rebuild_starter(request, context, intent, trace)

    currency = request.currency or "INR"
    city, (candidates, refresh_failed) = await asyncio.gather(
        refresh_city(maps, context.city_id, request),
        refresh_places(maps, context.selected, currency),
    )
    if city is None:
        add_trace(trace, "refresh_city", "The saved city details are unavailable.", "warning")
        return rebuild_starter(request, context, intent, trace)

    add_trace(
        trace,
        "refresh_saved_stops",
        f"Refreshed {len(candidates)} of {len(context.selected)} previous stops by Place ID.",
        "warning" if refresh_failed else "ok",
    )
    if not retains_eligible_stop(candidates, request, intent, preferred):
        spare = 3 - len(context.selected)
        alternatives = context.alternatives[:spare]
        if alternatives:
            refreshed, failed = await refresh_places(maps, alternatives, currency)
            candidates.extend(refreshed)
            refresh_failed = refresh_failed or failed
            add_trace(trace, "check_saved_alternatives", f"Checked {len(refreshed)} saved alternatives.")

    if not retains_eligible_stop(candidates, request, intent, preferred):
        category = context.selected[0].category if context.selected else intent.activities[0]
        if category == "food":
            query = "vegetarian restaurants" if normalized_constraints(request) & VEGETARIAN else "cafés and restaurants"
        else:
            query = SEARCH_TERMS[category]
        replacements = await search_places(maps, city, category, query, currency)
        candidates.extend(replacements or [])
        refresh_failed = refresh_failed or replacements is None
        add_trace(
            trace,
            "find_replacement",
            f"Found {len(replacements or [])} replacements in one targeted search.",
            "warning" if replacements is None else "ok",
        )

    unique = list({place.place_id: place for place in candidates}.values())
    result = await build_plan(
        request, intent, context.mode, city, unique, trace,
        maps=maps, lookup_failed=refresh_failed, preferred=preferred,
    )
    return PlanningRun(result, intent, context.mode, city, tuple(unique))
