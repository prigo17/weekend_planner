export type PlanRequest = {
  city: string;
  region?: string;
  country_code: string;
  budget: number;
  currency: string;
  start_time: string;
  available_time: string | number;
  mood: string;
  interests: string[];
  constraints: string[];
  skip_interest_question?: true;
};

export type PlannerForm = {
  city: string;
  region: string;
  country_code: string;
  budget: string;
  currency: string;
  start_time: string;
  available_time: string;
  mood: string;
  interests: string;
  vegetarian: boolean;
  quiet: boolean;
  other_constraints: string;
  skip_interest_question: boolean;
};

export type TraceStep = {
  step: string;
  status: "ok" | "warning" | "error";
  summary: string;
};

type Cost = { min: number; max: number };
export type Attribution = { name: string; url?: string };
export type Stop = {
  place_id: string;
  name: string;
  address: string;
  maps_url: string;
  start_time: string;
  end_time: string;
  walking_minutes_from_previous: number;
  estimated_cost: Cost;
  entry_fee_cap?: number;
  meal_budget_cap?: number;
  why_it_fits: string;
  source_url?: string;
  attributions: Attribution[];
};

export type City = { name: string; region?: string; country_code: string };
export type Itinerary = {
  city: City;
  currency: string;
  source: "demo" | "google";
  duration_minutes: number;
  window_start?: string;
  window_end?: string;
  scheduled_minutes?: number;
  estimated_cost: Cost;
  stops: Stop[];
  trade_off?: string;
};

type StarterStep = {
  activity: string;
  start_time: string;
  end_time: string;
  spend_cap: number;
  search_url: string;
  why_it_fits: string;
  checks: string[];
  suggested_place?: { name: string; maps_url: string; attributions: Attribution[] };
};

export type StarterReason = "sparse_data" | "lookup_unavailable" | "lookup_timeout" | "places_quota_exhausted";
export type FallbackReason = StarterReason | "model_timeout";
export type StarterOutline = {
  location: string;
  currency: string;
  window_start?: string;
  window_end?: string;
  steps: StarterStep[];
  source?: "ai";
  trade_off?: string;
};
export type CityChoice = { label: string; city: string; region?: string; country_code: string };
export type ClarificationField = "city" | "constraints" | "interests";
export type PlanEdits = Partial<Pick<PlanRequest, "budget" | "start_time" | "available_time">>;

export type PlanResponse = { trace: TraceStep[] } & (
  | { status: "planned"; plan: Itinerary; mode: "ai" | "fallback"; fallback_reason?: FallbackReason; revision_token: string }
  | { status: "starter_plan"; outline: StarterOutline; reason: StarterReason; revision_token: string }
  | { status: "needs_input"; field: ClarificationField; question: string; choices?: CityChoice[]; suggested_interests?: string[] }
  | { status: "no_plan"; field: string; message: string; next_step: string }
  | { status: "invalid_input"; message: string; field_errors: Record<string, string> }
  | { status: "revision_expired"; message: string }
  | { status: "server_error"; message: string }
);

export const emptyForm: PlannerForm = {
  city: "",
  region: "",
  country_code: "IN",
  budget: "2000",
  currency: "INR",
  start_time: "10:00",
  available_time: "4 hours",
  mood: "",
  interests: "",
  vegetarian: false,
  quiet: false,
  other_constraints: "",
  skip_interest_question: false,
};

function entries(value: string): string[] {
  return value.split(",").map((entry) => entry.trim()).filter(Boolean);
}

export function toRequest(form: PlannerForm): PlanRequest {
  const duration = form.available_time.trim();
  const constraints = entries(form.other_constraints);
  if (form.vegetarian) constraints.unshift("vegetarian");
  if (form.quiet) constraints.push("avoid crowded places");

  return {
    city: form.city.trim(),
    region: form.region.trim() || undefined,
    country_code: form.country_code.trim().toUpperCase(),
    budget: Number(form.budget),
    currency: form.currency.trim().toUpperCase(),
    start_time: form.start_time,
    available_time: /^\d+$/.test(duration) ? Number(duration) : duration,
    mood: form.mood.trim(),
    interests: entries(form.interests),
    constraints,
    ...(form.skip_interest_question ? { skip_interest_question: true } : {}),
  };
}

const TRACE_MEDIA_TYPE = "application/x-ndjson";

function readPlanResult(result: unknown): PlanResponse {
  if (!result || typeof result !== "object" || !("status" in result) || typeof result.status !== "string" ||
      !("trace" in result) || !Array.isArray(result.trace)) {
    throw new Error("Unexpected planner response");
  }
  return result as PlanResponse;
}

async function readTrace(body: ReadableStream<Uint8Array>, onStep: (step: TraceStep) => void): Promise<PlanResponse> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error("Planner stream ended before the result");
      const lines = (pending + decoder.decode(value, { stream: true })).split("\n");
      pending = lines.pop() ?? "";
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.type === "result") return readPlanResult(event.result);
        if (event.type !== "trace" || typeof event.step?.step !== "string" || typeof event.step.summary !== "string" ||
            !["ok", "warning", "error"].includes(event.step.status)) {
          throw new Error("Unexpected planner event");
        }
        onStep(event.step);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

async function requestPlan(
  endpoint: string,
  request: PlanRequest | { revision_token: string; changes: PlanEdits },
  onStep: (step: TraceStep) => void,
): Promise<PlanResponse> {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: TRACE_MEDIA_TYPE },
    body: JSON.stringify(request),
  });

  const mediaType = response.headers.get("content-type")?.split(";", 1)[0];
  if (mediaType === "application/json") return readPlanResult(await response.json());
  if (mediaType === TRACE_MEDIA_TYPE && response.body) return readTrace(response.body, onStep);
  throw new Error("Unexpected planner response");
}

export function createPlan(request: PlanRequest, onStep: (step: TraceStep) => void): Promise<PlanResponse> {
  return requestPlan("/api/plan", request, onStep);
}

export function revisePlan(token: string, changes: PlanEdits, onStep: (step: TraceStep) => void): Promise<PlanResponse> {
  return requestPlan("/api/plan/revise", { revision_token: token, changes }, onStep);
}

function comparableDuration(value: string | number): string | number {
  if (typeof value === "number") return value;
  const match = value.toLowerCase().match(/^(\d+)\s+(hours?|minutes?)$/);
  return match ? Number(match[1]) * (match[2].startsWith("hour") ? 60 : 1) : value;
}

export function revisionEdits(previous: PlanRequest, current: PlanRequest): PlanEdits | null {
  const { budget, start_time, available_time, ...currentPreferences } = current;
  const { budget: oldBudget, start_time: oldStart, available_time: oldDuration, ...oldPreferences } = previous;
  if (JSON.stringify(currentPreferences) !== JSON.stringify(oldPreferences)) return null;

  const changes: PlanEdits = {};
  if (oldBudget !== budget) changes.budget = budget;
  if (oldStart !== start_time) changes.start_time = start_time;
  if (comparableDuration(oldDuration) !== comparableDuration(available_time)) changes.available_time = available_time;
  return Object.keys(changes).length > 0 ? changes : null;
}

export function money(value: number, currency: string): string {
  try {
    return new Intl.NumberFormat("en-IN", { style: "currency", currency, maximumFractionDigits: 0 }).format(value);
  } catch {
    return currency + " " + value;
  }
}

export function costRange(cost: Cost, currency: string): string {
  if (cost.max === 0) return "Free";
  if (cost.min === cost.max) return money(cost.max, currency);
  return money(cost.min, currency) + "–" + money(cost.max, currency);
}

export function durationLabel(minutes: number): string {
  if (minutes < 60) return minutes + " min";
  const hours = Math.floor(minutes / 60);
  const remaining = minutes % 60;
  return hours + "h" + (remaining ? " " + remaining + "m" : "");
}
