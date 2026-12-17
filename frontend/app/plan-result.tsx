import { costRange, durationLabel, money } from "./plan-api";
import type { Attribution, CityChoice, ClarificationField, FallbackReason, Itinerary, PlanResponse, StarterOutline, StarterReason, TraceStep } from "./plan-api";

const fallbackMessages: Record<FallbackReason, string> = {
  places_quota_exhausted: "Google Places reached its daily search limit. Generate a fresh plan after the midnight Pacific reset to verify more places.",
  lookup_timeout: "Google Maps took too long to respond. Generate a fresh plan to retry the live checks.",
  lookup_unavailable: "Live place lookup is unavailable for this request.",
  sparse_data: "The listings lacked details needed for a confirmed itinerary.",
  model_timeout: "The draft timed out. The planner built this itinerary from the available place listings.",
};

function Trace({ steps, live }: { steps: TraceStep[]; live: boolean }) {
  if (!live && steps.length === 0) return null;
  return (
    <details className={live ? "trace trace-live" : "trace"} open>
      <summary>Planner trace <span>{live ? "In progress" : `${steps.length} ${steps.length === 1 ? "step" : "steps"}`}</span></summary>
      <ol aria-live={live ? "polite" : undefined} aria-relevant="additions">
        {steps.map((step, index) => (
          <li key={step.step + index}>
            <span className={"trace-dot " + step.status} aria-hidden="true" />
            <div>
              <strong>{step.step.replaceAll("_", " ")}</strong>
              <p>{step.summary}</p>
            </div>
          </li>
        ))}
      </ol>
    </details>
  );
}

function SourceCredits({ providers }: { providers: Attribution[] }) {
  if (providers.length === 0) return null;
  return (
    <div className="stop-links">
      {providers.map((provider) => provider.url
        ? <a key={provider.name} href={provider.url} target="_blank" rel="noreferrer">{provider.name} ↗</a>
        : <span key={provider.name}>{provider.name}</span>
      )}
    </div>
  );
}

function minutesBetween(start: string, end: string) {
  const [startHour, startMinute] = start.split(":").map(Number);
  const [endHour, endMinute] = end.split(":").map(Number);
  return (endHour - startHour) * 60 + endMinute - startMinute;
}

function PlanSummary({ minutes, windowStart, windowEnd, stopCount, timeLabel, timeNote, spendLabel, spend, spendDetails = [], tradeOff }: {
  minutes: number;
  windowStart?: string;
  windowEnd?: string;
  stopCount: number;
  timeLabel: string;
  timeNote?: string;
  spendLabel: string;
  spend: string;
  spendDetails?: string[];
  tradeOff?: string;
}) {
  const windowMinutes = windowStart && windowEnd ? minutesBetween(windowStart, windowEnd) : undefined;
  return (
    <div className="plan-summary">
      <dl className="summary-grid">
        <div>
          <dt>{timeLabel}</dt>
          <dd>{durationLabel(minutes)}{windowMinutes !== undefined && ` of ${durationLabel(windowMinutes)}`}</dd>
          <dd className="summary-detail">
            {windowStart && windowEnd && `${windowStart}–${windowEnd} · `}
            {stopCount} {stopCount === 1 ? "stop" : "stops"}
          </dd>
          {timeNote && <dd className="summary-detail">{timeNote}</dd>}
        </div>
        <div>
          <dt>{spendLabel}</dt>
          <dd>{spend}</dd>
          {spendDetails.map((detail) => <dd className="summary-detail" key={detail}>{detail}</dd>)}
        </div>
      </dl>
      {tradeOff && <p className="summary-trade-off">{tradeOff}</p>}
    </div>
  );
}

function ItineraryCard({ plan, preferQuiet, fallbackReason }: {
  plan: Itinerary;
  preferQuiet: boolean;
  fallbackReason?: FallbackReason;
}) {
  const entryBudget = plan.stops.reduce((total, stop) => total + (stop.entry_fee_cap ?? 0), 0);
  const mealBudget = plan.stops.reduce((total, stop) => total + (stop.meal_budget_cap ?? 0), 0);
  const reservedBudget = entryBudget + mealBudget;
  const hasListedCosts = plan.stops.some((stop) => stop.entry_fee_cap === undefined && stop.meal_budget_cap === undefined);
  const listedCosts = { min: plan.estimated_cost.min, max: plan.estimated_cost.max - reservedBudget };
  const spendDetails = [];
  if (reservedBudget && hasListedCosts) {
    spendDetails.push(listedCosts.max ? `${costRange(listedCosts, plan.currency)} in listed prices` : "Listed stops are free");
  }
  if (entryBudget > 0) spendDetails.push(`${money(entryBudget, plan.currency)} reserved for unlisted entry fees`);
  if (mealBudget > 0) spendDetails.push(`${money(mealBudget, plan.currency)} reserved for unlisted meal prices`);
  const lastStop = plan.stops.at(-1);
  const remaining = lastStop && plan.window_end ? minutesBetween(lastStop.end_time, plan.window_end) : 0;
  return (
    <>
      <div className="result-top">
        <div>
          <p className="result-kicker">Saturday itinerary</p>
          <h2 id="result-heading">{plan.city.name}</h2>
        </div>
        <span className="source-tag">{plan.source === "demo" ? "Bengaluru demo data" : "Google Maps"}</span>
      </div>
      {fallbackReason && <p className="result-note" role="status">{fallbackMessages[fallbackReason]}</p>}
      <PlanSummary
        minutes={plan.scheduled_minutes ?? plan.duration_minutes}
        windowStart={plan.window_start}
        windowEnd={plan.window_end}
        stopCount={plan.stops.length}
        timeLabel={plan.scheduled_minutes === undefined ? "Outing length" : "Planned time"}
        timeNote={plan.scheduled_minutes === undefined ? undefined : "Includes visits and walks"}
        spendLabel={reservedBudget ? "Planned spend per person" : "Estimated spend per person"}
        spend={reservedBudget ? `Up to ${money(plan.estimated_cost.max, plan.currency)}` : costRange(listedCosts, plan.currency)}
        spendDetails={spendDetails}
        tradeOff={plan.trade_off}
      />
      <ol className="timeline">
        {plan.stops.map((stop, index) => {
          const previousEnd = plan.stops[index - 1]?.end_time ?? plan.window_start;
          const gap = previousEnd ? minutesBetween(previousEnd, stop.start_time) - stop.walking_minutes_from_previous : 0;
          let cost = costRange(stop.estimated_cost, plan.currency);
          if (stop.entry_fee_cap !== undefined) cost = `${money(stop.entry_fee_cap, plan.currency)} entry cap`;
          if (stop.meal_budget_cap !== undefined) cost = `${money(stop.meal_budget_cap, plan.currency)} meal cap`;
          return (
            <li key={stop.place_id}>
              <span className="timeline-index" aria-hidden="true">{index + 1}</span>
              {stop.walking_minutes_from_previous > 0 && (
                <p className="walk-note">{stop.walking_minutes_from_previous} min walk from the last stop</p>
              )}
              {gap > 0 && <p className="walk-note">{durationLabel(gap)} of flexible time before this visit</p>}
              <div className="stop-meta">
                <span>{stop.start_time}–{stop.end_time}</span>
                <span>{cost}</span>
              </div>
              <h3>{stop.name}</h3>
              <p className="address">{stop.address}</p>
              <p>{stop.why_it_fits}</p>
              <div className="stop-links">
                <a href={stop.maps_url} target="_blank" rel="noreferrer">Open in Maps ↗</a>
                {stop.source_url && <a href={stop.source_url} target="_blank" rel="noreferrer">Place details ↗</a>}
              </div>
              <SourceCredits providers={stop.attributions} />
            </li>
          );
        })}
      </ol>
      {remaining > 0 && (
        <p className="result-note">{durationLabel(remaining)} of flexible time after the last stop, until {plan.window_end}.</p>
      )}
      {preferQuiet && <p className="result-note">Crowd levels are unverified. The planner favours quieter types of activities where possible.</p>}
      <p className="result-note">Times are local. Costs and walking times are estimates. Check opening hours before you go.</p>
      {plan.source === "google" && (
        <p className="result-note">Google walking directions may be missing clear sidewalks or pedestrian paths.</p>
      )}
    </>
  );
}

function StarterCard({ outline, reason }: { outline: StarterOutline; reason: StarterReason }) {
  const hasDraft = outline.source === "ai";
  const minutes = outline.steps.reduce((total, step) => total + minutesBetween(step.start_time, step.end_time), 0);
  const totalCap = outline.steps.reduce((total, step) => total + step.spend_cap, 0);
  return (
    <>
      <p className="result-kicker">Starter plan</p>
      <h2 id="result-heading">{outline.location}</h2>
      <p className="result-note" role="status">{fallbackMessages[reason]}</p>
      <p className="result-note">
        {hasDraft
          ? "These stops and times are suggestions. Verify the places, opening hours, prices and travel before you go."
          : "Use these time blocks and spend caps as a starting point."}
      </p>
      <PlanSummary
        minutes={minutes}
        windowStart={outline.window_start}
        windowEnd={outline.window_end}
        stopCount={outline.steps.length}
        timeLabel="Suggested visit time"
        timeNote="Check travel between stops"
        spendLabel="Suggested spending cap per person"
        spend={`Up to ${money(totalCap, outline.currency)}`}
        tradeOff={outline.trade_off}
      />
      <ol className="timeline">
        {outline.steps.map((step, index) => (
          <li key={step.start_time}>
            <span className="timeline-index" aria-hidden="true">{index + 1}</span>
            <div className="stop-meta">
              <span>{step.start_time}–{step.end_time}</span>
              <span>{money(step.spend_cap, outline.currency)} cap</span>
            </div>
            <h3>{step.activity}</h3>
            <p>{step.why_it_fits}</p>
            <ul className="checks">{step.checks.map((check) => <li key={check}>{check}</li>)}</ul>
            <div className="stop-links">
              <a href={step.search_url} target="_blank" rel="noreferrer" aria-label={hasDraft ? `Find ${step.activity} on Google Maps` : undefined}>
                {hasDraft ? "Find on Google Maps ↗" : "Search nearby ↗"}
              </a>
              {step.suggested_place && (
                <a href={step.suggested_place.maps_url} target="_blank" rel="noreferrer">{step.suggested_place.name} on Google Maps ↗</a>
              )}
            </div>
            {step.suggested_place && <SourceCredits providers={step.suggested_place.attributions} />}
          </li>
        ))}
      </ol>
    </>
  );
}

type ClarificationActions = {
  onChooseCity: (choice: CityChoice) => void;
  onChooseInterest: (interest: string | null) => void;
  onEditField: (field: ClarificationField) => void;
};

const editLabels: Record<ClarificationField, string> = {
  city: "Edit location",
  constraints: "Edit constraint",
  interests: "Edit interests",
};

export function ClarificationPrompt({ result, busy, onChooseCity, onChooseInterest, onEditField }: ClarificationActions & {
  result: Extract<PlanResponse, { status: "needs_input" }>;
  busy: boolean;
}) {
  return (
    <>
      <p data-clarification tabIndex={-1}>{result.question}</p>
      {result.choices?.map((choice) => (
        <button className="button secondary choice" key={choice.label} type="button" disabled={busy} onClick={() => onChooseCity(choice)}>
          {choice.label}
        </button>
      ))}
      {result.suggested_interests?.map((interest) => (
        <button className="button secondary choice" key={interest} type="button" disabled={busy} onClick={() => onChooseInterest(interest)}>
          {interest}
        </button>
      ))}
      {result.field === "interests" && (
        <button className="button secondary choice" type="button" disabled={busy} onClick={() => onChooseInterest(null)}>
          Surprise me
        </button>
      )}
      <button className="button secondary choice" type="button" disabled={busy} onClick={() => onEditField(result.field)}>
        {editLabels[result.field]}
      </button>
    </>
  );
}

export default function PlanResult({
  result,
  busy,
  traceSteps,
  preferQuiet,
  onChooseCity,
  onChooseInterest,
  onEditField,
}: ClarificationActions & {
  result: PlanResponse | null;
  busy: boolean;
  traceSteps: TraceStep[];
  preferQuiet: boolean;
}) {
  const trace = <Trace steps={traceSteps} live={busy} />;
  if (!result) {
    if (busy) return (
      <div className="result-content">
        <h2 id="result-heading">Putting Saturday together</h2>
        <p>Checking places, time and budget.</p>
        {trace}
      </div>
    );
    return (
      <div className="empty-result">
        <div className="empty-route" aria-hidden="true"><i /><i /><i /></div>
        <h2 id="result-heading">Your itinerary</h2>
        <p>Generate a plan to see nearby stops, walking time and estimated costs.</p>
      </div>
    );
  }

  let content;
  switch (result.status) {
    case "planned":
      content = <ItineraryCard plan={result.plan} preferQuiet={preferQuiet} fallbackReason={result.fallback_reason} />;
      break;
    case "starter_plan":
      content = <StarterCard outline={result.outline} reason={result.reason} />;
      break;
    case "needs_input":
      content = (
        <>
          <h2 id="result-heading">One detail to confirm</h2>
          <ClarificationPrompt result={result} busy={busy} onChooseCity={onChooseCity} onChooseInterest={onChooseInterest} onEditField={onEditField} />
        </>
      );
      break;
    default:
      content = (
        <>
          <h2 id="result-heading">{result.status === "no_plan" ? "Try a small change" : "Couldn’t generate a plan"}</h2>
          <p role="alert">{result.message}</p>
          {result.status === "no_plan" && <p>{result.next_step}</p>}
        </>
      );
  }
  return <div className="result-content">{busy && trace}{content}{!busy && trace}</div>;
}
