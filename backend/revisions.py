import asyncio
import base64
import binascii
import hmac
import json
import os
import secrets
from dataclasses import replace
from time import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from catalog import DEMO_PLACES, demo_city_for
from models import (
    Budget,
    Category,
    FallbackReason,
    Intent,
    ItineraryDraft,
    MAX_DRAFT_STOPS,
    Place,
    Planned,
    PlanMode,
    PlanRequest,
    PlanResult,
    Source,
    StarterPlan,
    StarterReason,
    TraceStep,
    VisitMinutes,
)
from planner import (
    SEARCH_TERMS,
    VEGETARIAN,
    PlanningRun,
    add_trace,
    build_plan,
    candidates_for,
    choose_visits,
    generate_plan,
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
    visit_minutes: VisitMinutes | None = None
    draft_reason: str | None = None
    draft_order: int | None = None

    @classmethod
    def from_place(cls, place: Place):
        return cls(
            place_id=place.place_id,
            category=place.category,
            visit_minutes=place.visit_minutes,
            draft_reason=place.draft_reason,
            draft_order=place.draft_order,
        )


class RevisionContext(BaseModel):
    version: Literal[1] = 1
    expires_at: int
    request: PlanRequest
    intent: Intent | None
    mode: PlanMode
    result_type: Literal["planned", "starter_plan"]
    starter_reason: StarterReason | None = None
    starter_draft: ItineraryDraft | None = None
    fallback_reason: FallbackReason | None = None
    city_id: str | None = None
    source: Source | None = None
    selected: list[PlaceReference] = Field(default_factory=list, max_length=MAX_DRAFT_STOPS)
    alternatives: list[PlaceReference] = Field(default_factory=list, max_length=6)
    drafted: bool = False


class InvalidRevision(Exception):
    pass


class ExpiredRevision(Exception):
    pass


def signing_key() -> bytes:
    credentials = (os.environ.get("OPENAI_API_KEY", ""), os.environ.get("GOOGLE_MAPS_API_KEY", ""))
    if not any(credentials):
        return _LOCAL_SIGNING_KEY
    # Derive a key dedicated to revision signing across instances with the same configuration.
    return hmac.digest(json.dumps(credentials).encode(), b"weekend-planner/revision-signing/v1", "sha256")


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


def add_revision_token(
    run: PlanningRun, request: PlanRequest, previous: RevisionContext | None = None
) -> PlanResult:
    result = run.result
    if not isinstance(result, (Planned, StarterPlan)):
        return result
    candidates = {(place.place_id, place.draft_order): place for place in run.candidates}
    selected = []
    if isinstance(result, Planned):
        for stop in result.plan.stops:
            if place := candidates.get((stop.place_id, stop.draft_order)):
                selected.append(PlaceReference.from_place(place))
    excluded = {reference.place_id for reference in selected}
    options = [PlaceReference.from_place(place) for place in candidates.values()]
    if previous and run.city and previous.city_id == run.city.place_id:
        options.extend(previous.selected + previous.alternatives)
    alternatives = []
    for option in options:
        if option.place_id not in excluded:
            alternatives.append(option)
            excluded.add(option.place_id)
        if len(alternatives) == 6:
            break
    context = RevisionContext(
        expires_at=int(time()) + TOKEN_LIFETIME_SECONDS,
        request=request,
        intent=run.intent,
        mode=run.mode,
        result_type=result.status,
        starter_reason=result.reason if isinstance(result, StarterPlan) else None,
        starter_draft=run.starter_draft,
        fallback_reason=result.fallback_reason if isinstance(result, Planned) else None,
        city_id=run.city.place_id if run.city else None,
        source=run.city.source if run.city else None,
        selected=selected,
        alternatives=alternatives,
        drafted=run.drafted,
    )
    payload = base64url(context.model_dump_json().encode())
    result.revision_token = (payload + b"." + sign(payload)).decode("ascii")
    return result


def retains_eligible_stop(
    places: list[Place], request: PlanRequest, intent: Intent, preferred: tuple[str, ...], *, drafted: bool = False
) -> bool:
    _, eligible = candidates_for(places, request)
    return bool(choose_visits(eligible, request, intent, shortlist_walk, preferred, drafted=drafted))


async def refresh_places(
    maps: GoogleMaps, references: list[PlaceReference], currency: str
) -> tuple[list[Place], bool]:
    async def fetch(reference: PlaceReference):
        try:
            place = await maps.details(reference.place_id, reference.category, currency)
            if place:
                return replace(
                    place,
                    visit_minutes=reference.visit_minutes or place.visit_minutes,
                    draft_reason=reference.draft_reason,
                    draft_order=reference.draft_order,
                )
        except ProviderUnavailable:
            pass
        return None

    refreshed = await asyncio.gather(*(fetch(reference) for reference in references))
    return [place for place in refreshed if place is not None], any(place is None for place in refreshed)


async def refresh_city(maps: GoogleMaps, city_id: str, request: PlanRequest):
    try:
        return await maps.city_by_id(city_id, request)
    except ProviderUnavailable:
        return None


def rebuild_starter(
    request: PlanRequest, context: RevisionContext, intent: Intent, trace: list[TraceStep],
    reason: StarterReason | None = None,
) -> PlanningRun:
    reason = reason or context.starter_reason or "lookup_unavailable"
    result = starter_plan(request, intent, trace, reason, draft=context.starter_draft)
    return PlanningRun(result, intent, context.mode, starter_draft=context.starter_draft)


async def revise_plan(request: PlanRequest, context: RevisionContext, providers: Providers) -> PlanningRun:
    trace: list[TraceStep] = []
    intent = context.intent or rules_intent(request)
    preferred = tuple(reference.place_id for reference in context.selected)
    summary = (
        "Reused your preferences and saved AI suggestions for the budget or time edit."
        if context.starter_draft else
        "Reused the existing city context, preferences and saved stop IDs for the budget or time edit."
    )
    add_trace(trace, "restore_revision_context", summary)

    if context.result_type == "starter_plan":
        return rebuild_starter(request, context, intent, trace)

    if context.source == "demo":
        demo = demo_city_for(request)
        if demo:
            selected = [place for place in DEMO_PLACES if place.place_id in preferred]
            candidates = selected if retains_eligible_stop(selected, request, intent, preferred) else list(DEMO_PLACES)
            add_trace(trace, "refresh_saved_stops", "Rechecked the saved stops against the Bengaluru demo catalogue.")
            result = await build_plan(request, intent, context.mode, demo, candidates, trace, preferred=preferred)
            if isinstance(result, Planned):
                result.fallback_reason = context.fallback_reason or "lookup_unavailable"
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
        return rebuild_starter(request, context, intent, trace, maps.lookup_issue)

    add_trace(
        trace,
        "refresh_saved_stops",
        f"Refreshed {len(candidates)} of {len(context.selected)} previous stops by Place ID.",
        "warning" if refresh_failed else "ok",
    )
    can_reuse = retains_eligible_stop(candidates, request, intent, preferred, drafted=context.drafted)
    room_to_expand = context.drafted and (
        request.available_time > context.request.available_time or request.budget > context.request.budget
    )
    if not can_reuse or room_to_expand:
        limit = MAX_DRAFT_STOPS if context.drafted else 3
        spare = limit - len(context.selected)
        alternatives = context.alternatives[:spare]
        if alternatives:
            refreshed, failed = await refresh_places(maps, alternatives, currency)
            candidates.extend(refreshed)
            refresh_failed = refresh_failed or failed
            add_trace(trace, "check_saved_alternatives", f"Checked {len(refreshed)} saved alternatives.")

    replacement_lookup_failed = False
    if not retains_eligible_stop(candidates, request, intent, preferred, drafted=context.drafted):
        category = context.selected[0].category if context.selected else intent.activities[0]
        if category == "food":
            query = "vegetarian restaurants" if normalized_constraints(request) & VEGETARIAN else "cafés and restaurants"
        else:
            query = SEARCH_TERMS[category]
        replacements = await search_places(maps, city, category, query, currency)
        candidates.extend(replacements or [])
        replacement_lookup_failed = replacements is None
        refresh_failed = refresh_failed or replacement_lookup_failed
        add_trace(
            trace,
            "find_replacement",
            f"Found {len(replacements or [])} replacements in one targeted search.",
            "warning" if replacements is None else "ok",
        )

    unique = list({place.place_id: place for place in candidates}.values())
    result = await build_plan(
        request, intent, context.mode, city, unique, trace,
        maps=maps, lookup_failed=refresh_failed, preferred=preferred, drafted=context.drafted,
    )
    if result.status != "planned" and context.drafted and providers.ai and not replacement_lookup_failed:
        add_trace(trace, "redraft_after_revision", "The saved stops and targeted replacement could not fit the edit. Requested a new draft.")
        replanned = await generate_plan(request, providers)
        replanned.result.trace = trace + replanned.result.trace
        return replanned
    if isinstance(result, Planned) and not result.fallback_reason and context.fallback_reason == "model_timeout":
        result.fallback_reason = context.fallback_reason
    return PlanningRun(result, intent, context.mode, city, tuple(unique), drafted=context.drafted)
