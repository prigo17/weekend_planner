import { costRange, durationLabel, money } from "./plan-api";
import type { Attribution, CityChoice, Itinerary, PlanResponse, StarterOutline, TraceStep } from "./plan-api";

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

function ItineraryCard({ plan, preferQuiet }: { plan: Itinerary; preferQuiet: boolean }) {
  const entryBudget = plan.stops.reduce((total, stop) => total + (stop.entry_fee_cap ?? 0), 0);
  const hasListedCosts = plan.stops.some((stop) => stop.estimated_cost !== undefined);
  return (
    <>
      <div className="result-top">
        <div>
          <p className="result-kicker">Saturday itinerary</p>
          <h2 id="result-heading">{plan.city.name}</h2>
        </div>
        <span className="source-tag">{plan.source === "demo" ? "Bengaluru demo data" : "Google Maps"}</span>
      </div>
      <dl className="summary-grid">
        <div>
          <dt>{entryBudget ? "Listed costs" : "Estimated spend"}</dt>
          <dd>{hasListedCosts ? costRange(plan.estimated_cost, plan.currency) : "Pending"}</dd>
        </div>
        <div><dt>Outing length</dt><dd>{durationLabel(plan.duration_minutes)}</dd></div>
        <div><dt>Stops</dt><dd>{plan.stops.length}</dd></div>
      </dl>
      <ol className="timeline">
        {plan.stops.map((stop, index) => (
          <li key={stop.place_id}>
            <span className="timeline-index" aria-hidden="true">{index + 1}</span>
            {stop.walking_minutes_from_previous > 0 && (
              <p className="walk-note">{stop.walking_minutes_from_previous} min walk from the last stop</p>
            )}
            <div className="stop-meta">
              <span>{stop.start_time}–{stop.end_time}</span>
              {stop.estimated_cost && <span>{costRange(stop.estimated_cost, plan.currency)}</span>}
              {stop.entry_fee_cap !== undefined && <span>{money(stop.entry_fee_cap, plan.currency)} entry cap</span>}
            </div>
            <h3>{stop.name}</h3>
            <p className="address">{stop.address}</p>
            <p>{stop.why_it_fits}</p>
            {stop.entry_fee_cap !== undefined && <p className="result-note">Confirm the entry fee before visiting.</p>}
            <div className="stop-links">
              <a href={stop.maps_url} target="_blank" rel="noreferrer">Open in Maps ↗</a>
              {stop.source_url && <a href={stop.source_url} target="_blank" rel="noreferrer">Place details ↗</a>}
            </div>
            <SourceCredits providers={stop.attributions} />
          </li>
        ))}
      </ol>
      {entryBudget > 0 && (
        <p className="result-note">This plan sets aside {money(entryBudget, plan.currency)} of your budget for entry fees to check.</p>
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

function StarterCard({ outline, reason }: { outline: StarterOutline; reason: "sparse_data" | "lookup_unavailable" }) {
  return (
    <>
      <p className="result-kicker">Starter plan</p>
      <h2 id="result-heading">{outline.location}</h2>
      <p className="result-note">
        {reason === "lookup_unavailable" ? "Live place lookup is unavailable for this request." : "The listings lacked details needed for a confirmed itinerary."}
        {" "}Use these time blocks and spend caps as a starting point.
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
              <a href={step.search_url} target="_blank" rel="noreferrer">Search nearby ↗</a>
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
      content = <ItineraryCard plan={result.plan} preferQuiet={preferQuiet} />;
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
