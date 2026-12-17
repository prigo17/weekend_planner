"use client";

import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import PlanResult, { ClarificationPrompt } from "./plan-result";
import { createPlan, emptyForm, revisePlan, revisionEdits, toRequest } from "./plan-api";
import type { CityChoice, ClarificationField, PlannerForm, PlanRequest, PlanResponse, TraceStep } from "./plan-api";

type PlanFeedback = Exclude<PlanResponse, { status: "planned" | "starter_plan" }>;

const clarificationInputs: Record<ClarificationField, string> = {
  city: "region",
  constraints: "other_constraints",
  interests: "interests",
};

function focusInput(input: HTMLElement | null | undefined) {
  if (!input) return false;
  const details = input.closest("details");
  if (details) details.open = true;
  input.focus();
  return true;
}

export default function Page() {
  const [form, setForm] = useState<PlannerForm>(emptyForm);
  const [result, setResult] = useState<PlanResponse | null>(null);
  const [accepted, setAccepted] = useState<{ request: PlanRequest; token: string } | null>(null);
  const [revisionFeedback, setRevisionFeedback] = useState<PlanFeedback | null>(null);
  const [busy, setBusy] = useState(false);
  const [revising, setRevising] = useState(false);
  const [liveTrace, setLiveTrace] = useState<TraceStep[]>([]);
  const [preferQuiet, setPreferQuiet] = useState(false);
  const formRef = useRef<HTMLFormElement>(null);
  const resultRef = useRef<HTMLElement>(null);
  const feedback = revisionFeedback ?? result;
  const completedTrace = revisionFeedback?.trace.length ? revisionFeedback.trace : result?.trace;
  const traceSteps = busy ? liveTrace : completedTrace ?? [];
  const fieldErrors = new Map<string, string>();
  if (feedback?.status === "invalid_input") {
    for (const [path, message] of Object.entries(feedback.field_errors)) {
      const [field] = path.replace(/^changes\./, "").split(".");
      if (!fieldErrors.has(field)) fieldErrors.set(field, message);
    }
  }
  const canRevise = Boolean(accepted && revisionEdits(accepted.request, toRequest(form)));

  useEffect(() => {
    if (!feedback && !busy) return;
    if (!busy && feedback?.status === "invalid_input") {
      const invalidField = formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]');
      if (focusInput(invalidField)) return;
    }
    if (!busy && feedback?.status === "needs_input") {
      resultRef.current?.querySelector<HTMLElement>("[data-clarification]")?.focus();
    } else if (window.matchMedia("(max-width: 760px)").matches) {
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      resultRef.current?.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
    }
  }, [busy, feedback]);

  function setField<Key extends keyof PlannerForm>(key: Key, value: PlannerForm[Key]) {
    setForm((previous) => ({
      ...previous,
      [key]: value,
      skip_interest_question: key === "mood" || key === "interests" ? false : previous.skip_interest_question,
    }));
  }

  async function generate(fields: PlannerForm) {
    if (busy) return;
    const payload = toRequest(fields);
    const changes = accepted ? revisionEdits(accepted.request, payload) : null;
    setBusy(true);
    setRevising(Boolean(changes));
    setRevisionFeedback(null);
    setLiveTrace([]);
    const steps: TraceStep[] = [];
    function showStep(step: TraceStep) {
      steps.push(step);
      setLiveTrace([...steps]);
    }
    try {
      const response = accepted && changes
        ? await revisePlan(accepted.token, changes, showStep)
        : await createPlan(payload, showStep);
      if (response.status === "planned" || response.status === "starter_plan") {
        setResult(response);
        setAccepted({ request: payload, token: response.revision_token });
        const quietConstraint = /^(quiet|avoid crowds|avoid crowded places|low crowds|prefer quiet places)$/i;
        setPreferQuiet(payload.constraints.some((constraint) => quietConstraint.test(constraint)));
      } else if (changes) {
        setRevisionFeedback(response);
        if (
          response.status === "revision_expired" ||
          (response.status === "invalid_input" && response.field_errors.revision_token)
        ) {
          setAccepted(null);
        }
      } else {
        setAccepted(null);
        setResult(response);
      }
    } catch {
      const error: PlanFeedback = {
        status: "server_error",
        message: "The planner service is temporarily unreachable. Try again in a moment.",
        trace: steps,
      };
      if (changes) setRevisionFeedback(error);
      else {
        setAccepted(null);
        setResult(error);
      }
    } finally {
      setBusy(false);
    }
  }

  function chooseCity(choice: CityChoice) {
    setForm((previous) => ({
      ...previous,
      city: choice.city,
      region: choice.region ?? "",
      country_code: choice.country_code,
    }));
    focusInput(document.getElementById("city"));
  }

  function editClarification(field: ClarificationField) {
    focusInput(document.getElementById(clarificationInputs[field]));
  }

  function chooseInterest(interest: string | null) {
    const preferences = {
      ...form,
      interests: interest ?? form.interests,
      skip_interest_question: interest === null,
    };
    setForm(preferences);
    void generate(preferences);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void generate(form);
  }

  function errorFor(key: string) {
    const error = fieldErrors.get(key);
    return error && <span className="field-error" id={key + "-error"}>{error}</span>;
  }

  function errorAttributes(key: string) {
    const error = fieldErrors.get(key);
    return { "aria-invalid": Boolean(error), "aria-describedby": error ? key + "-error" : undefined };
  }

  return (
    <>
      <header className="site-header">
        <div className="shell header-inner">
          <a href="/" className="wordmark"><span aria-hidden="true">✦</span> Saturday Planner</a>
        </div>
      </header>
      <main className="shell">
        <section className="intro">
          <h1>Plan your <em>Saturday.</em></h1>
          <p>Find a local outing that fits your time, budget and mood.</p>
        </section>

        <div className="workspace">
          <section className="panel form-panel" aria-labelledby="preferences-heading">
            <h2 id="preferences-heading">Your preferences</h2>
            <form ref={formRef} onSubmit={submit}>
              <label htmlFor="city">City</label>
              <input id="city" required value={form.city} onChange={(event) => setField("city", event.target.value)} {...errorAttributes("city")} />
              {errorFor("city")}

              <details className="location-options">
                <summary>State, country and currency</summary>
                <label htmlFor="region">State or region <span className="optional">optional</span></label>
                <input id="region" value={form.region} onChange={(event) => setField("region", event.target.value)} {...errorAttributes("region")} />
                {errorFor("region")}
                <div className="field-row">
                  <div>
                    <label htmlFor="country_code">Country code</label>
                    <input id="country_code" required maxLength={2} placeholder="IN" value={form.country_code} onChange={(event) => setField("country_code", event.target.value)} {...errorAttributes("country_code")} />
                    {errorFor("country_code")}
                  </div>
                  <div>
                    <label htmlFor="currency">Currency code</label>
                    <input id="currency" required maxLength={3} placeholder="INR" value={form.currency} onChange={(event) => setField("currency", event.target.value)} {...errorAttributes("currency")} />
                    {errorFor("currency")}
                  </div>
                </div>
              </details>

              <div className="field-row">
                <div>
                  <label htmlFor="budget">Budget per person</label>
                  <div className="currency-input">
                    <span aria-hidden="true">{form.currency.trim().toUpperCase() === "INR" ? "₹" : form.currency}</span>
                    <input id="budget" type="number" min="0" step="1" required value={form.budget} onChange={(event) => setField("budget", event.target.value)} {...errorAttributes("budget")} />
                  </div>
                  {errorFor("budget")}
                </div>
                <div>
                  <label htmlFor="start_time">Start time</label>
                  <input id="start_time" type="time" required value={form.start_time} onChange={(event) => setField("start_time", event.target.value)} {...errorAttributes("start_time")} />
                  {errorFor("start_time")}
                </div>
              </div>

              <label htmlFor="available_time">Available time</label>
              <input id="available_time" required placeholder="e.g. 4 hours or 90 minutes" value={form.available_time} onChange={(event) => setField("available_time", event.target.value)} {...errorAttributes("available_time")} />
              {errorFor("available_time")}

              <label htmlFor="mood">How are you feeling?</label>
              <textarea id="mood" required rows={2} maxLength={300} placeholder="e.g. Tired but up for something fun" value={form.mood} onChange={(event) => setField("mood", event.target.value)} {...errorAttributes("mood")} />
              {errorFor("mood")}

              <label htmlFor="interests">Interests <span className="optional">comma-separated</span></label>
              <input id="interests" placeholder="e.g. Food, music, walks" value={form.interests} onChange={(event) => setField("interests", event.target.value)} {...errorAttributes("interests")} />
              {errorFor("interests")}

              <fieldset>
                <legend>Constraints</legend>
                <div className="chips">
                  <label><input type="checkbox" checked={form.vegetarian} onChange={(event) => setField("vegetarian", event.target.checked)} />Vegetarian</label>
                  <label><input type="checkbox" checked={form.quiet} onChange={(event) => setField("quiet", event.target.checked)} />Prefer fewer crowds</label>
                </div>
                <label htmlFor="other_constraints" className="sr-only">Other constraints</label>
                <input id="other_constraints" placeholder="Other constraints, separated by commas" value={form.other_constraints} onChange={(event) => setField("other_constraints", event.target.value)} {...errorAttributes("constraints")} />
                {errorFor("constraints")}
              </fieldset>

              <button className="button primary" type="submit" disabled={busy}>
                {busy ? (revising ? "Revising plan…" : "Planning your Saturday…") : (canRevise ? "Revise plan" : "Generate plan")}
                <span aria-hidden="true">→</span>
              </button>
            </form>
          </section>

          <section ref={resultRef} className="panel result-panel" aria-labelledby="result-heading">
            {revisionFeedback && (
              <div className="revision-feedback">
                {revisionFeedback.status === "needs_input" ? (
                  <ClarificationPrompt result={revisionFeedback} busy={busy} onChooseCity={chooseCity} onChooseInterest={chooseInterest} onEditField={editClarification} />
                ) : (
                  <p role="alert">{fieldErrors.get("revision_token") ?? revisionFeedback.message}</p>
                )}
                {revisionFeedback.status === "no_plan" && <p>{revisionFeedback.next_step}</p>}
              </div>
            )}
            <PlanResult result={result} busy={busy} traceSteps={traceSteps} preferQuiet={preferQuiet} onChooseCity={chooseCity} onChooseInterest={chooseInterest} onEditField={editClarification} />
          </section>
        </div>
      </main>
    </>
  );
}
