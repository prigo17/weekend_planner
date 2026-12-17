import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator


ActivityCategory = Literal["park", "museum", "books", "music", "market", "sightseeing"]
Category = Literal[ActivityCategory, "food"]
Pace = Literal["gentle", "steady", "active"]
Source = Literal["demo", "google"]
PlanMode = Literal["ai", "fallback"]
StarterReason = Literal["sparse_data", "lookup_unavailable", "lookup_timeout", "places_quota_exhausted"]
FallbackReason = StarterReason | Literal["model_timeout"]
ShortText = Annotated[str, Field(min_length=1, max_length=100)]
Budget = Annotated[int, Field(strict=True, ge=0, le=9_007_199_254_740_991)]
MAX_DRAFT_STOPS = 5
VisitMinutes = Annotated[int, Field(strict=True, ge=15, le=150)]


def clock(minutes: int) -> str:
    return f"{minutes // 60:02}:{minutes % 60:02}"


def clock_minutes(value: str) -> int:
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    city: ShortText
    region: ShortText | None = None
    country_code: str = Field(default="IN", pattern=r"^[A-Z]{2}$")
    budget: Budget
    currency: str | None = Field(default=None, validate_default=True, pattern=r"^[A-Z]{3}$")
    start_time: str = Field(default="10:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    available_time: int = Field(strict=True, ge=30, le=720)
    mood: Annotated[str, Field(min_length=1, max_length=300)]
    interests: list[ShortText] = Field(max_length=12)
    constraints: list[ShortText] = Field(max_length=12)
    skip_interest_question: bool = Field(default=False, strict=True)

    @field_validator("country_code", mode="before")
    @classmethod
    def normalize_country(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("currency", mode="before")
    @classmethod
    def currency_for_country(cls, value, info: ValidationInfo):
        if value is None:
            if info.data.get("country_code") == "IN":
                return "INR"
            raise ValueError("Enter a three-letter currency code.")
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("available_time", mode="before")
    @classmethod
    def duration_in_minutes(cls, value):
        if isinstance(value, str):
            match = re.fullmatch(r"(\d{1,3})\s+(hours?|minutes?)", value.strip().lower())
            if not match:
                raise ValueError('Enter minutes or a duration such as "4 hours".')
            amount, unit = match.groups()
            return int(amount) * (60 if unit.startswith("hour") else 1)
        return value

    @field_validator("available_time")
    @classmethod
    def saturday_window(cls, value: int, info: ValidationInfo) -> int:
        start = info.data.get("start_time")
        if start is not None and clock_minutes(start) + value > 24 * 60:
            raise ValueError("Choose a start and duration that finish by Saturday midnight.")
        return value

    @property
    def start(self) -> int:
        return clock_minutes(self.start_time)

    @property
    def end(self) -> int:
        return self.start + self.available_time


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pace: Pace
    activities: list[ActivityCategory] = Field(min_length=1, max_length=2)


class DraftStop(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: ShortText
    category: Category
    visit_minutes: VisitMinutes
    backup: str = Field(max_length=100)
    reason: str = Field(min_length=1, max_length=200)


class ItineraryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pace: Pace
    stops: list[DraftStop] = Field(min_length=1, max_length=MAX_DRAFT_STOPS)


class Attribution(BaseModel):
    name: str
    url: str | None = None


@dataclass(frozen=True)
class City:
    place_id: str
    name: str
    region: str | None
    country_code: str
    source: Source
    bounds: dict | None = None

    @property
    def label(self) -> str:
        return ", ".join(part for part in (self.name, self.region) if part)


@dataclass(frozen=True)
class Place:
    place_id: str
    name: str
    address: str
    category: Category
    maps_url: str
    source: Source
    saturday_hours: tuple[tuple[int, int], ...] | None
    price: tuple[int, int] | None
    currency: str | None
    visit_minutes: int
    vegetarian: bool | None = None
    location: tuple[float, float] | None = None
    source_url: str | None = None
    attributions: tuple[Attribution, ...] = ()
    types: tuple[str, ...] = ()
    rating: float | None = None
    review_count: int = 0
    draft_reason: str | None = None
    draft_order: int | None = None
    named_in_draft: bool = False


@dataclass(frozen=True)
class Visit:
    place: Place
    start: int
    end: int
    walk: int


class TraceStep(BaseModel):
    step: str
    status: Literal["ok", "warning", "error"]
    summary: str


class MoneyRange(BaseModel):
    min: int
    max: int


class CityView(BaseModel):
    name: str
    region: str | None = None
    country_code: str


class Stop(BaseModel):
    place_id: str
    name: str
    address: str
    maps_url: str
    start_time: str
    end_time: str
    walking_minutes_from_previous: int
    estimated_cost: MoneyRange
    entry_fee_cap: int | None = Field(default=None, gt=0)
    meal_budget_cap: int | None = Field(default=None, gt=0)
    why_it_fits: str
    source_url: str | None = None
    attributions: tuple[Attribution, ...] = ()
    draft_order: int | None = Field(default=None, exclude=True)


class Itinerary(BaseModel):
    city: CityView
    currency: str
    source: Source
    duration_minutes: int
    window_start: str
    window_end: str
    scheduled_minutes: int
    estimated_cost: MoneyRange
    stops: list[Stop]
    trade_off: str | None = None


class SuggestedPlace(BaseModel):
    name: str
    maps_url: str
    attributions: tuple[Attribution, ...] = ()


class StarterStep(BaseModel):
    activity: str
    start_time: str
    end_time: str
    spend_cap: int
    search_url: str
    why_it_fits: str
    checks: list[str]
    suggested_place: SuggestedPlace | None = None


class StarterOutline(BaseModel):
    location: str
    currency: str
    window_start: str
    window_end: str
    steps: list[StarterStep]
    source: Literal["ai"] | None = None
    trade_off: str | None = None


class Result(BaseModel):
    trace: list[TraceStep]


class Planned(Result):
    status: Literal["planned"] = "planned"
    plan: Itinerary
    mode: PlanMode
    fallback_reason: FallbackReason | None = None
    revision_token: str | None = None


class StarterPlan(Result):
    status: Literal["starter_plan"] = "starter_plan"
    outline: StarterOutline
    reason: StarterReason
    revision_token: str | None = None


class CityChoice(BaseModel):
    label: str
    city: str
    region: str | None = None
    country_code: str


class NeedsInput(Result):
    status: Literal["needs_input"] = "needs_input"
    field: Literal["city", "constraints", "interests"]
    question: str
    choices: list[CityChoice] | None = None
    suggested_interests: list[ShortText] | None = None


class NoPlan(Result):
    status: Literal["no_plan"] = "no_plan"
    field: str
    message: str
    next_step: str


PlanResult = Annotated[Planned | StarterPlan | NeedsInput | NoPlan, Field(discriminator="status")]
