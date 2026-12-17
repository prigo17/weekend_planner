import { costRange, durationLabel, money } from "./plan-api";
import type { Attribution, CityChoice, FallbackReason, Itinerary, PlanResponse, StarterOutline, StarterReason, TraceStep } from "./plan-api";

const fallbackMessages: Record<FallbackReason, string> = {
  places_quota_exhausted: "Google Places reached its daily search limit. Generate a fresh plan after the midnight Pacific reset to verify more places.",
  lookup_timeout: "Google Maps took too long to respond. Generate a fresh plan to retry the live checks.",
  lookup_unavailable: "Live place lookup is unavailable for this request.",
  sparse_data: "The listings lacked details needed for a confirmed itinerary.",
  model_timeout: "The AI draft timed out. The planner built this itinerary from the available place listings.",
};

function Trace({ steps }: { steps: TraceStep[] }) {
  if (steps.length === 0) return null;
  return (
    <details className="trace" open>
      <summary>Planner trace <span>{steps.length} steps</span></summary>
      <ol>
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
      <dl className="summary-grid">
        <div>
          <dt>{reservedBudget ? "Listed costs" : "Estimated spend"}</dt>
          <dd>{hasListedCosts ? costRange(listedCosts, plan.currency) : "Pending"}</dd>
        </div>
        <div>
          <dt>{plan.scheduled_minutes === undefined ? "Outing length" : "Planned time"}</dt>
          <dd>{durationLabel(plan.scheduled_minutes ?? plan.duration_minutes)}</dd>
        </div>
        <div><dt>Stops</dt><dd>{plan.stops.length}</dd></div>
      </dl>
      {plan.window_start && plan.window_end && (
        <p className="result-note">{plan.window_start}–{plan.window_end} Saturday window. Planned time includes visits and walks.</p>
      )}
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
      {entryBudget > 0 && (
        <p className="result-note">This plan sets aside {money(entryBudget, plan.currency)} of your budget for entry fees to check.</p>
      )}
      {mealBudget > 0 && (
        <p className="result-note">This plan sets aside {money(mealBudget, plan.currency)} for meals with prices to check.</p>
      )}
      {plan.trade_off && <p className="result-note">{plan.trade_off}</p>}
      {preferQuiet && <p className="result-note">Crowd levels are unverified. The planner favours quieter types of activities where possible.</p>}
      <p className="result-note">Times are local. Costs and walking times are estimates. Check opening hours before you go.</p>
      {plan.source === "google" && (
        <p className="result-note">Google walking directions may be missing clear sidewalks or pedestrian paths.</p>
      )}
    </>
  );
}

function StarterCard({ outline, reason }: { outline: StarterOutline; reason: StarterReason }) {
  const aiDraft = outline.source === "ai";
  return (
    <>
      <p className="result-kicker">{aiDraft ? "AI starter plan" : "Starter plan"}</p>
      <h2 id="result-heading">{outline.location}</h2>
      <p className="result-note" role="status">{fallbackMessages[reason]}</p>
      <p className="result-note">
        {aiDraft
          ? "AI-suggested stops and times. Verify the places, opening hours, prices and travel before you go."
          : "Use these time blocks and spend caps as a starting point."}
      </p>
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
              <a href={step.search_url} target="_blank" rel="noreferrer" aria-label={aiDraft ? `Find ${step.activity} on Google Maps` : undefined}>
                {aiDraft ? "Find on Google Maps ↗" : "Search nearby ↗"}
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

export default function PlanResult({
  result,
  busy,
  preferQuiet,
  onChooseCity,
}: {
  result: PlanResponse | null;
  busy: boolean;
  preferQuiet: boolean;
  onChooseCity: (choice: CityChoice) => void;
}) {
  if (!result) {
    return (
      <div className="empty-result" aria-live="polite">
        <div className="empty-route" aria-hidden="true"><i /><i /><i /></div>
        <h2 id="result-heading">{busy ? "Putting Saturday together" : "Your itinerary"}</h2>
        <p>{busy ? "Checking places, time and budget." : "Generate a plan to see nearby stops, walking time and estimated costs."}</p>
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
          <p>{result.question}</p>
          {result.choices?.map((choice) => (
            <button className="button secondary choice" key={choice.label} onClick={() => onChooseCity(choice)}>
              {choice.label}
            </button>
          ))}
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
  return <div className="result-content">{content}<Trace steps={result.trace} /></div>;
}
