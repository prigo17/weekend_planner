# Perfect Saturday Planner

Plan a Saturday around your city, budget, available time, mood, interests, and constraints. The v1 deliverable is a public, single-page web app a reviewer can open and use directly. This README records the agreed design for the two-hour build. [Assignment brief](INSTRUCTIONS.MD)

## Run locally

Use Python 3.12 or 3.13 with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22 or newer with npm. Start the API and frontend in two terminals from the repository root.

### FastAPI with live providers

For a first-time setup, copy `backend/.env.example` to `backend/.env` and set `OPENAI_API_KEY` and `GOOGLE_MAPS_API_KEY`. Google Maps needs Geocoding v4, Places API (New), and Routes API. The default OpenAI model is `gpt-5.4-mini`.

```sh
cd backend
uv run --locked --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000
```

Use `--env-file .env` each time you start the backend to load the credentials from the file. Restart FastAPI after editing it.

To try the starter plan with Google Maps disabled, start FastAPI with the OpenAI key configured and override the Maps key for that process.

```sh
cd backend
GOOGLE_MAPS_API_KEY= uv run --locked --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000
```

### Next.js

```sh
cd frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

The Next.js dev server forwards planner API requests to FastAPI on port 8000. [Open the local planner](http://127.0.0.1:3000)

### Key-free demo

To exercise the demo catalogue and starter fallback, launch FastAPI with the provider keys unset.

```sh
cd backend
env -u OPENAI_API_KEY -u GOOGLE_MAPS_API_KEY uv run --locked --no-env-file uvicorn main:app --host 127.0.0.1 --port 8000
```

### Environment settings

Set the same values as server environment variables on a hosted deployment. Keep real credentials in the ignored environment file or the hosting dashboard.

FastAPI derives a revision signing key from the configured server-side provider credentials. Instances with the same credentials can verify each other's tokens. After changing the credentials, generate a fresh plan. The key-free demo uses a temporary signing key that resets when FastAPI restarts.

## Check the app

- Enter the assignment's Bangalore request and select **Generate plan**. Check that the result shows named stops, a vegetarian food option, fit explanations and a trace. The itinerary should stay between 10:00 and 14:00 and within the ₹2,000 per-person budget. [Assignment inputs](INSTRUCTIONS.MD#required-input)
- For a live generation, look for **Draft Itinerary** in the planner trace. It describes the drafted route and suggested visit lengths. With Google Maps disabled, check for **Starter plan** and the details to verify before visiting. A verified GPT itinerary has `mode: "ai"` in the API response. Budget and time revisions usually reuse saved stops and show **Restore Revision Context**.
- After selecting **Generate plan**, watch **Planner trace**. **Parse User Preferences** should appear while the request is still in progress. More steps appear as checks finish, and the completed trace remains with the itinerary or starter plan.
- With live providers, try **Udaipur** for four hours and **Jaipur** for six hours from 10:00. Use interests such as food, walks and monuments, select vegetarian, and ask for scenic stops followed by lunch. Check the named visits, confirmed walks, listed prices or spending caps, and flexible time within the window.
- On each city's result, lower the budget from ₹2,000 to ₹1,500 and select **Revise plan**. Then shorten the window and revise again. Check the spending and time limits, and look for the saved context and refreshed stops in the trace.
- Try **Udupi** with the keys unset to exercise the starter time blocks, spending caps, and local search links.
- Change an existing plan's duration to `26 hours`. Check that **Available time** receives focus, the message gives the accepted range, and the itinerary and edits are preserved. A four-hour window starting at 23:00 should instead explain the Saturday midnight boundary.
- Enter `step-free throughout` as a constraint. Check that the clarification keeps your inputs and **Edit constraint** returns focus to the constraint field. For an ambiguous city, check that the choices are available and **Edit location** opens the state or region input.
- Enter **Anything nice** as the mood and leave interests blank. Check that the planner asks what you want to do. Select **Museums** to generate from that interest, use **Edit interests** to add your own, or select **Surprise me** to proceed with the original preferences. A specific request such as **Lunch and a walk** proceeds directly.

Run the API tests, frontend build and type checks from the repository root.

```sh
uv run --project backend --locked python -m unittest discover -s backend -v
npm --prefix frontend run build
npm --prefix frontend run typecheck
```

## Scope

India is the primary market and acceptance target. The app defaults to India and INR, and looks up places at request time for metros and smaller towns. International cities use the same flow with an explicit country and currency on a best-effort basis. The quality of each named itinerary depends on the listings available for that city.

## Functional requirements

1. **Collect preferences.** Provide a form for the six assignment inputs, with an editable local Saturday start time that defaults to 10:00. When the activity preferences contain only generic phrases such as “anything nice,” ask one activity question before drafting. The user can choose an interest, enter their own, or let the planner choose.
2. **Resolve the city.** Accept city names and aliases such as Bangalore and Bengaluru. If the location is ambiguous, ask the user to choose a match or add a state or region. Keep their other inputs in the form.
3. **Create a named itinerary.** GPT proposes an ordered outing of up to five stops in one walkable area, with visit lengths and nearby backups. Show each verified stop's name, address, Maps link, scheduled time, cost information, and reason for the visit.
4. **Check the schedule and budget.** Each visit must fit the listing's usual Saturday hours, and every walking leg must fit the local window. Aim to use most of the window and show any flexible time. Keep listed upper prices and any spending caps within the per-person budget. Label caps for unlisted entry or meal costs so the user can check them.
5. **Apply constraints according to the available evidence.** For `vegetarian`, include food stops with listing evidence of vegetarian options. Treat `avoid crowded places` as a preference for quieter activity types or times and show crowd levels as unverified. Ask a focused question when a mandatory constraint is unclear or falls outside what the planner can evaluate. Use a starter plan if a supported constraint depends on missing listing data and a valid shorter itinerary is unavailable.
6. **Handle incomplete results.** Return a shorter valid itinerary when it fits, a starter plan when place data is unavailable or incomplete, or an actionable explanation when the available options conflict with the request.
7. **Revise a plan.** Let the user edit the budget, start time, or available time after generating a plan. Reuse the resolved city, interpreted preferences, and previous stop IDs where available. Keep the stops that still fit and return a complete revised result.
8. **Show the agent trace.** Initial generation runs at least three distinct functions on the named itinerary path. Show completed steps and their outcomes as they happen. On revision, report the context reused and the checks or lookups that ran again.

## Non-functional requirements

| Area | Requirement |
| --- | --- |
| Access | A signed-out reviewer can complete the flow on desktop or mobile. The form works with a keyboard and has visible loading and field-error states. |
| Latency | Target a result within 15 seconds under normal demo conditions. Set provider deadlines within that budget and return a usable fallback when a dependency times out. |
| Cost | A full plan uses one model call and one city geocode. It can verify up to five names, three backup names, and two searches in one nearby area. Check up to four walking legs and two repair legs. The rules fallback can use up to three Places searches and two walking checks. An ordinary revision refreshes up to five saved listings and uses at most one targeted Places search. |
| Data handling | Keep credentials on the server and Maps listing and route details within the request. Send user preferences to the model. Carry validated preferences, drafted visit durations and reasons, and permitted Place IDs in a signed revision token. Limit application logs to operational status and timing. Display Google Maps and any applicable source attribution on place results. |
| Reliability | Apply the same time, budget, and constraint checks to AI-assisted and rules-based named itineraries. Allow a valid partial result when an individual lookup fails. |

For assignment evaluation, the Maps Demo Key covers Geocoding v4, Places API (New), and Compute Routes under Google's published daily quotas. Display the provider's walking-route notice with walking results. [Maps Demo Key](https://developers.google.com/maps/billing-and-pricing/demo-key-setup) · [Places policies and attribution](https://developers.google.com/maps/documentation/places/web-service/policies) · [Route travel modes](https://developers.google.com/maps/documentation/routes/reference/rest/v2/RouteTravelMode)

## Core entities

| Entity | Fields and purpose |
| --- | --- |
| **Preferences** | City text, optional region, country code, budget and currency, local start time, available minutes, mood, interests, and constraints. |
| **Resolved city** | Canonical city and region, country code, coordinates, and search bounds. The city, region, and country code are returned with a named itinerary. |
| **Place candidate** | Provider place ID, name, category, address, coordinates, Maps link, operating status, usual Saturday hours, price range or price level, and dietary evidence. Missing provider fields remain unknown. |
| **Itinerary** | `city`, `currency`, `duration_minutes`, `window_start`, `window_end`, `scheduled_minutes`, `estimated_cost`, ordered `stops`, and an optional `trade_off`. Duration is elapsed time from first stop to last stop. Scheduled minutes count visits and walks. The summary shows minutes planned out of the requested window and the spending maximum alongside listed prices and reserved caps. |
| **Itinerary stop** | `place_id`, `name`, `address`, `maps_url`, local `start_time` and `end_time`, `walking_minutes_from_previous`, `estimated_cost`, and `why_it_fits`. Walking minutes are zero for the first stop. `entry_fee_cap` or `meal_budget_cap` flags a budget allowance for an unlisted price. |
| **Starter outline** | `location` as a display label, `currency`, `window_start`, `window_end`, ordered `steps`, and an optional `trade_off`. Each step has an `activity` description, local `start_time` and `end_time`, `spend_cap`, `search_url`, `why_it_fits`, and a list of `checks`. The summary counts suggested visits and combines spending caps. An optional `suggested_place` includes a name and Maps link when a listing is available. |
| **Revision context** | Validated input snapshot, any available preference interpretation and its source, the previous result type, and available city and stop Place IDs. The server signs this context with a schema version and expiry. |
| **Trace step** | `step` identifies the function, `status` is `ok`, `warning`, or `error`, and `summary` describes the observed outcome for the user. |

## API contract

`GET /` serves the planner form. Both POST endpoints accept JSON and return the complete result and trace.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/plan` | Generate a plan from the full set of current preferences. |
| `POST /api/plan/revise` | Apply budget or time edits to the result identified by a revision token. |

### Full plan request

| Field | Type | Rules |
| --- | --- | --- |
| `city` | String | Required. The city or town entered by the user. |
| `region` | String | Optional state, province, or region for disambiguation. |
| `country_code` | String | Optional ISO 3166-1 alpha-2 country code. Defaults to `IN`. |
| `budget` | Integer | Required. Non-negative per-person budget in whole currency units. Zero requests a free plan. |
| `currency` | String | ISO 4217 currency code. Defaults to `INR` for India and is required for other countries. Prices in a different currency count as unknown. |
| `available_time` | Integer or string | Required. Whole minutes or a whole number followed by a unit, such as `"4 hours"` or `"90 minutes"`. Accepted units are hour, hours, minute, and minutes. The range is 30–720 minutes. |
| `start_time` | String | Optional local 24-hour `HH:mm`. Defaults to `10:00`. The availability window must fit within Saturday. |
| `mood` | String | Required short text describing how the user feels or what pace they want. |
| `interests` | String array | Required. An empty array means the user is open to suggestions. |
| `constraints` | String array | Required. An empty array means the user has supplied no extra constraints. |
| `skip_interest_question` | Boolean | Optional, defaults to `false`. Send `true` when the user chooses to leave the activity selection to the planner. |

The assignment example is valid as submitted.

```json
{
  "city": "Bangalore",
  "budget": 2000,
  "available_time": "4 hours",
  "mood": "tired but wants to do something fun",
  "interests": ["food", "music", "walks"],
  "constraints": ["vegetarian", "avoid crowded places"]
}
```

### Revision request

Send the latest accepted `revision_token` and a `changes` object with at least one edit to `budget`, `available_time`, or `start_time`. These fields follow the full plan rules. FastAPI merges them into the token's input snapshot and validates the resulting request, including the full Saturday window. Submit a full plan request for changes to location, currency, mood, interests, or constraints.

For example, apply a ₹1,500 budget and a three-hour window.

```json
{
  "revision_token": "<token from the previous result>",
  "changes": {
    "budget": 1500,
    "available_time": "3 hours"
  }
}
```

### Shared response

Every response includes `status` and a `trace` array. The trace can be empty when the request fails before any planner function runs. Schedule times use the destination's local Saturday clock. A stop can end at `24:00` when it finishes exactly at the Saturday boundary.

| HTTP | `status` | Additional fields |
| --- | --- | --- |
| `200` | `planned` | `plan` contains the itinerary and its source. `mode` identifies a GPT draft or the rules fallback. An optional `fallback_reason` explains degraded results, including `model_timeout`. Includes a fresh `revision_token`. |
| `200` | `starter_plan` | `outline` is a complete starter outline. `reason` is `sparse_data`, `lookup_unavailable`, `lookup_timeout`, or `places_quota_exhausted`. `outline.source: "ai"` identifies unverified GPT suggestions. Includes a fresh `revision_token`. |
| `200` | `needs_input` | `field` is `city`, `constraints`, or `interests`. `question` is a single actionable prompt. Optional city `choices` contain a display `label`, `city`, `region` when known, and `country_code`. An interests question includes `suggested_interests` to use in a new plan request. |
| `200` | `no_plan` | `field` identifies the input limiting the itinerary. `message` explains the blocker and `next_step` suggests one change. |
| `400` | `invalid_input` | `message` and `field_errors`, keyed by input name. Use `_request` for malformed JSON, `revision_token` for an invalid token, and `changes` for an empty edit. Use paths such as `changes.budget` for errors in individual edits. |
| `410` | `revision_expired` | Revision only. A `message` indicates the token expired. The form can send its current inputs to `POST /api/plan` to generate a fresh result. |
| `500` | `server_error` | A user-facing `message` for an unexpected failure. |

### Live trace

Send `Accept: application/x-ndjson` to either POST endpoint to receive newline-delimited JSON as work finishes. Each completed step arrives as `{"type":"trace","step":{...}}`. The stream ends with exactly one `{"type":"result","result":{...}}` containing the full response and trace. Validation and expired-revision errors caught before streaming still use JSON and their usual HTTP status. An unexpected failure after streaming starts ends with a `server_error` result event. The browser treats a stream that closes without a result as a failed request and leaves the previous itinerary visible if it was revising one. Callers that omit this header receive the ordinary JSON response.

### Revision token

FastAPI signs the context with a server-only key and gives each token a 15-minute lifetime. The page holds the token with the displayed result and sends it in the revision request body. FastAPI checks the signature, schema version, and expiry before contacting providers. A successful revision replaces the displayed result and token together. When a revision produces an error or a prompt, the page keeps the last accepted result and the user's edits. If the token is invalid or expired, the next submission generates a fresh plan from the current inputs.

The token carries the merged inputs, any available preference interpretation, the previous result type, and available Place IDs for the city, ordered stops, and shortlisted alternatives. It also carries the reason for fallback and the AI draft used for a starter outline so that budget and time edits can reuse it. Google permits retaining Place IDs. Fetch names, addresses, hours, prices, dietary evidence, and walking estimates when needed for the new result. [Places caching policy](https://developers.google.com/maps/documentation/places/web-service/policies) · [Place Details API](https://developers.google.com/maps/documentation/places/web-service/place-details) · [Routes caching terms](https://cloud.google.com/maps-platform/terms/maps-service-terms)

## High-level design

- **Frontend.** Next.js and TypeScript render the planner form at `/` and display the itinerary, fallback, and trace.
- **Backend.** Python and FastAPI serve both planning endpoints and share the itinerary and fallback logic. Pydantic validates the request and response models. FastAPI maps request validation errors to the documented HTTP `400` response. Each revision can restore its context from its signed token. [FastAPI request models](https://fastapi.tiangolo.com/tutorial/body/) · [FastAPI validation errors](https://fastapi.tiangolo.com/tutorial/handling-errors/#override-request-validation-exceptions)
- **Hosting.** Vercel Services, currently in beta, deploys both services from this repository under one public domain. Route `/api/plan` and `/api/plan/revise` to FastAPI and page requests to Next.js. [Vercel Services](https://vercel.com/docs/services) · [Services routing](https://vercel.com/docs/services/routing)

```mermaid
flowchart TD
    Form["Next.js planner form"] -->|"Generate"| Validate["FastAPI validates and normalises input"]
    Form -->|"Apply edits"| Revise["Verify token and reuse city, preferences and stop IDs"]
    Validate -->|"Missing activity preference or unclear constraint"| Clarify["Ask one clarifying question"]
    Validate --> Context["Resolve city and draft an ordered itinerary with GPT"]
    Context -->|"City needs clarification"| Clarify
    Context --> Search["Verify named stops and nearby alternatives with Places"]
    Context -->|"City lookup unavailable"| Starter["Return a starter plan"]
    Search --> Build["Confirm walking legs and schedule the verified visits"]
    Revise -->|"Check prior stops first"| Build
    Build --> Planned["Return the named itinerary"]
    Build -->|"Insufficient listing data"| Starter
    Build -->|"Known options cannot fit"| NoPlan["Explain the blocker and suggest a change"]
```

1. **`parseUserPreferences`** validates the body, normalises the duration to minutes, and applies the country, currency, and start-time defaults.
2. **`resolveCity`** confirms the place and search area using Google Geocoding v4. Ask for clarification when the result is ambiguous or the city can't be identified. [Geocoding API v4](https://developers.google.com/maps/documentation/geocoding/geocoding-v4-overview)
3. **`draftItinerary`** uses structured output from `gpt-5.4-mini` to choose a pace, named stops in order, visit lengths, and nearby backups. If the draft is unavailable, use the built-in rules. [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
4. **`verifyDraftedPlaces`** matches names within the resolved city using Places Text Search. Check usual Saturday hours, vegetarian evidence, and prices. If the draft is short or spread across town, compare nearby alternatives in the strongest walkable area. [Places Text Search](https://developers.google.com/maps/documentation/places/web-service/text-search) · [Places data fields](https://developers.google.com/maps/documentation/places/web-service/data-fields)
5. **`buildItinerary`** checks the chosen walking legs with Routes and calculates the final local times. Preserve the drafted order where it fits and shorten visits or swap stops within their documented limits. Show any unused time and flag admission or menu prices that need checking. [Routes API](https://developers.google.com/maps/documentation/routes/compute_route_directions)

### Budget and time revisions

| Edit | Reuse | Recheck |
| --- | --- | --- |
| Budget | Confirmed city ID, interpreted preferences, and existing stops as the first candidates. | Fetch current costs and keep the original stops when their upper estimates fit. Try a shorter plan, a saved alternative, or one targeted search if a replacement is needed. |
| Start time or available time | Confirmed city ID, interpreted preferences, and existing stop IDs. | Fetch usual Saturday hours, check walking times as needed, and move or drop stops so visits and transfers fit the new window. |
| Budget and time together | The same context in a single revision. | Fetch each candidate's details once per request and check both limits on the same itinerary. |

When reusing a named itinerary, refresh the listing details by Place ID and validate the updated constraints. Keep the drafted order and visit lengths where they fit. A larger window or budget can bring back saved alternatives. Try one targeted replacement if the saved stops fail. If a drafted itinerary still cannot fit and lookup is available, request a new draft. Starter revisions recalculate time blocks and spending caps from the edited inputs.

## Starter plan fallback

| Condition | Result |
| --- | --- |
| Model times out, and the place data supports a valid itinerary | Return a named itinerary with `mode: "fallback"` and record the model outcome in the trace. |
| A lookup or walking leg fails, and a shorter itinerary still fits | Return the valid shorter itinerary and record the failed step. |
| Google Places confirms its daily Text Search limit | Skip additional Text Search requests for that planning run. Show the quota reason and return the usable verified portion or an AI starter plan when a draft is available. |
| Listings are sparse, required details are missing, or a provider is unavailable | Return a starter plan with the reason and the checks needed before visiting. Use the starter plan when a sightseeing request would otherwise return only a meal. |
| The city, a mandatory constraint, or a vague activity preference needs clarification | Ask one question and keep the form filled in. |
| Available options are known to conflict with the requested budget, time, or constraints | Return `no_plan` with the blocker and one suggested change. |

A starter plan gives the user time blocks that fit their Saturday window, search links for relevant activities in their city, and suggested spend caps that sum to at most their budget. When Maps is unavailable and GPT provided a draft, use its named stops as suggestions and explicitly ask users to check hours, prices, travel time and any vegetarian requirement. A budget or time revision recalculates the blocks from the saved draft. When city lookup is unavailable, build the search links from the location the user entered. [Google Maps search links](https://developers.google.com/maps/documentation/urls/get-started)

## Acceptance checks

| Scenario | Expected result |
| --- | --- |
| Bangalore assignment example | Submitting the assignment inputs through the form returns a `planned` result with named Bengaluru stops between 10:00 and 14:00 local time and an estimated upper cost of at most ₹2,000. Food stops have vegetarian evidence, crowd levels are marked unverified, and each stop explains its fit. The trace shows at least three executed functions. |
| Jaipur sightseeing and lunch | For six hours from 10:00, look for walkable landmarks before a vegetarian lunch. Show any unlisted entry fees with separate caps. The listed upper spend and fee caps together stay within budget. |
| Mumbai, Jaipur, and Udupi | Each lookup uses the requested city. Named results use nearby places and show walking time. Sparse data yields a clearly labelled starter plan. |
| Invalid duration or ambiguous city | The first invalid field receives focus and shows an actionable message. A location clarification offers city choices and an edit action. Both preserve the user's other inputs. |
| Model timeout | A rules-based named itinerary is returned when the place and route data supports one. Its trace records the model timeout. |
| Maps outage or sparse listings | A starter outline stays within the time window, keeps suggested spend caps within budget, and links to local searches. |
| Known options exceed a hard limit | The result identifies the blocking input and suggests one adjustment. |
| International city | Country and currency are explicit, and the same planning and fallback flow applies. |
| Budget edit from ₹2,000 to ₹1,500 | Submit a revision and keep the earlier stops if their upper cost estimate fits ₹1,500. The trace shows reuse of the city and preference interpretation and a targeted cost check. |
| Shorter duration or later start | Reuse existing stops as candidates and return a retimed or shorter plan within the new Saturday window. Recheck hours and walking time and return a fresh token. |
| Expired revision token | Return HTTP `410` with `revision_expired` before provider calls. The current form inputs can generate a fresh plan. |

During the two-hour build, verify the full-plan flow and one graceful failure from the public UI before testing revisions. Check the live Maps results for the Bangalore example early so the demo has named places with the hours, prices or free-entry evidence, and dietary information needed to pass the itinerary checks. [Places data fields](https://developers.google.com/maps/documentation/places/web-service/data-fields)

## Submission checklist

- Include the public URL and verify the assignment example plus a graceful failure in a signed-out browser.
- Include the GitHub repository or a zip and add the actual local setup and run instructions to this README.
- Optionally include a Loom demo under two minutes. [Assignment brief](INSTRUCTIONS.MD)

## AI tool use

Codex helped turn the assignment into the API and UI design, then implemented the planner in separate, tested feature commits. It used API tests and desktop and mobile browser checks to verify the Bangalore example, fallback, and revision flows.
