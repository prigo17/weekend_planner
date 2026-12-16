# Perfect Saturday Planner

Plan a Saturday around your city, budget, available time, mood, interests, and constraints. The v1 deliverable is a public, single-page web app a reviewer can open and use directly. This README records the agreed design for the two-hour build. [Assignment brief](INSTRUCTIONS.MD)

## Run locally

Use Python 3.12 or 3.13 with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22 or newer with npm. Start the API and frontend in two terminals from the repository root.

```sh
cd backend
uv sync --locked
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

```sh
cd frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

Open [the local planner](http://127.0.0.1:3000). The key-free demo uses a small, labelled Bengaluru catalogue. The Next.js dev server forwards planner API requests to FastAPI on port 8000.

### Enable live providers

Copy \`backend/.env.example\` to \`backend/.env\` to configure the optional server-side credentials. A Google Maps key with Geocoding v4, Places API (New) and Routes API enabled supplies live city, place and walking data. An OpenAI key enables model-based preference interpretation. The built-in rules and starter fallback cover provider errors.

\`\`\`sh
cd backend
uv run --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000
\`\`\`

Set the same values as server environment variables on a hosted deployment. Keep real credentials in the ignored environment file or the hosting dashboard.

Set \`REVISION_TOKEN_SECRET\` to a private value of at least 32 bytes on a hosted deployment so revisions can be verified across instances. Generate one with \`openssl rand -hex 32\`. Local runs with an empty value use a process-local signing key, and restarting FastAPI creates a new key.

## Check the app

- Select **Try Bangalore example**. Check that the result shows named stops, a vegetarian food option, fit explanations and a trace. The itinerary should stay between 10:00 and 14:00 and within the ₹2,000 per-person budget.
- Change the city to **Udupi** and generate again in key-free mode. Check that the starter plan has time blocks, suggested spending caps, and local search links.
- Load the Bangalore example again, change the budget to ₹1,500, and select **Revise plan**. Check that the two stops remain and the trace says the planner reused the city context and preferences.
- Change the available time to **45 minutes** and revise again. Check that the revised itinerary fits the shorter window.
- Enter a four-hour duration with a 23:00 start. Check that the form shows a field error and preserves the last accepted itinerary and your edits.

Run the API tests, frontend build and type checks from the repository root.

```sh
uv run --project backend --locked python -m unittest discover -s backend -v
npm --prefix frontend run build
npm --prefix frontend run typecheck
```

## Scope

India is the primary market and acceptance target. The app defaults to India and INR, and looks up places at request time for metros and smaller towns. International cities use the same flow with an explicit country and currency on a best-effort basis. The quality of each named itinerary depends on the listings available for that city.

## Functional requirements

1. **Collect preferences.** Provide a form for the six assignment inputs, with an editable local Saturday start time that defaults to 10:00. A **Try example** action fills in the assignment's Bangalore request.
2. **Resolve the city.** Accept city names and aliases such as Bangalore and Bengaluru. If the location is ambiguous, ask the user to choose a match or add a state or region. Keep their other inputs in the form.
3. **Create a named itinerary.** Choose one to three stops in a walkable area. Show each stop's name, address, Maps link, scheduled time, cost information, and one sentence explaining the fit. When the user asks for sightseeing and lunch, look for up to two landmarks and a nearby meal after the visits.
4. **Check the schedule and budget.** Each visit must fit the listing's usual Saturday hours. Visits, walks, and any gaps must fit within the user's local time window. Keep listed upper cost estimates and any entry fee caps within the per-person budget. For a landmark with listed hours and an unknown admission price, ask the user to confirm the fee fits the cap before visiting.
5. **Apply constraints according to the available evidence.** For `vegetarian`, include food stops with listing evidence of vegetarian options. Treat `avoid crowded places` as a preference for quieter activity types or times and show crowd levels as unverified. Ask a focused question when a mandatory constraint is unclear or falls outside what the planner can evaluate. Use a starter plan if a supported constraint depends on missing listing data and a valid shorter itinerary is unavailable.
6. **Handle incomplete results.** Return a shorter valid itinerary when it fits, a starter plan when place data is unavailable or incomplete, or an actionable explanation when the available options conflict with the request.
7. **Revise a plan.** Let the user edit the budget, start time, or available time after generating a plan. Reuse the resolved city, interpreted preferences, and previous stop IDs where available. Keep the stops that still fit and return a complete revised result.
8. **Show the agent trace.** Initial generation runs at least three distinct functions on the named itinerary path. Show the functions that ran and their outcomes. On revision, report the context reused and the checks or lookups that ran again.

## Non-functional requirements

| Area | Requirement |
| --- | --- |
| Access | A signed-out reviewer can complete the flow on desktop or mobile. The form works with a keyboard and has visible loading and field-error states. |
| Latency | Target a result within 15 seconds under normal demo conditions. Set provider deadlines within that budget and return a usable fallback when a dependency times out. |
| Cost | Cap a full plan at one model call, one geocode, three Places searches, and two walking route lookups. A revision can use up to three Place Details calls and one targeted Places search, within the same geocode and route limits. Request only the required provider fields. |
| Data handling | Keep credentials on the server and Maps listing and route details within the request. Carry validated preferences, the app's interpretation, and permitted Place IDs in a signed revision token. Limit application logs to operational status and timing. Display Google Maps and any applicable source attribution on place results. |
| Reliability | Apply the same time, budget, and constraint checks to AI-assisted and rules-based named itineraries. Allow a valid partial result when an individual lookup fails. |

For assignment evaluation, the Maps Demo Key covers Geocoding v4, Places API (New), and Compute Routes under Google's published daily quotas. Display the provider's walking-route notice with walking results. [Maps Demo Key](https://developers.google.com/maps/billing-and-pricing/demo-key-setup) · [Places policies and attribution](https://developers.google.com/maps/documentation/places/web-service/policies) · [Route travel modes](https://developers.google.com/maps/documentation/routes/reference/rest/v2/RouteTravelMode)

## Core entities

| Entity | Fields and purpose |
| --- | --- |
| **Preferences** | City text, optional region, country code, budget and currency, local start time, available minutes, mood, interests, and constraints. |
| **Resolved city** | Canonical city and region, country code, coordinates, and search bounds. The city, region, and country code are returned with a named itinerary. |
| **Place candidate** | Provider place ID, name, category, address, coordinates, Maps link, operating status, usual Saturday hours, price range or price level, and dietary evidence. Missing provider fields remain unknown. |
| **Itinerary** | `city`, `currency`, `duration_minutes`, `estimated_cost`, ordered `stops`, and an optional `trade_off`. The city includes `name`, `region` when known, and `country_code`. The numeric `min` and `max` sum the stop ranges, including any entry fee caps in the upper bound. The UI displays listed costs separately from these caps. |
| **Itinerary stop** | `place_id`, `name`, `address`, `maps_url`, local `start_time` and `end_time`, `walking_minutes_from_previous`, `estimated_cost`, and `why_it_fits`. Walking minutes are zero for the first stop. For a landmark with an unlisted fee, `entry_fee_cap` flags that its cost range from zero to the cap is a budget allowance. |
| **Starter outline** | `location` as a display label, `currency`, and ordered `steps`. Each step has an `activity` description, local `start_time` and `end_time`, `spend_cap`, `search_url`, `why_it_fits`, and a list of `checks`. An optional `suggested_place` includes a name and Maps link when a listing is available. |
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
| `200` | `planned` | `plan` is a complete itinerary. `mode` is `ai` or `fallback`, depending on the source of the preference interpretation. Includes a fresh `revision_token`. |
| `200` | `starter_plan` | `outline` is a complete starter outline. `reason` is `sparse_data` or `lookup_unavailable`. Includes a fresh `revision_token`. |
| `200` | `needs_input` | `field` identifies the input to clarify. `question` is a single actionable prompt. Optional `choices` contain a display `label`, `city`, `region` when known, and `country_code`. |
| `200` | `no_plan` | `field` identifies the input limiting the itinerary. `message` explains the blocker and `next_step` suggests one change. |
| `400` | `invalid_input` | `message` and `field_errors`, keyed by input name. Use `_request` for malformed JSON, `revision_token` for an invalid token, and `changes` for an empty edit. Use paths such as `changes.budget` for errors in individual edits. |
| `410` | `revision_expired` | Revision only. A `message` indicates the token expired. The form can send its current inputs to `POST /api/plan` to generate a fresh result. |
| `500` | `server_error` | A user-facing `message` for an unexpected failure. |

### Revision token

FastAPI signs the context with a server-only key and gives each token a 15-minute lifetime. The page holds the token with the displayed result and sends it in the revision request body. FastAPI checks the signature, schema version, and expiry before contacting providers. A successful revision replaces the displayed result and token together. When a revision produces an error or a prompt, the page keeps the last accepted result and the user's edits. The next revision includes the differences from the last accepted inputs.

The token carries the merged inputs, any available preference interpretation, the previous result type, and available Place IDs for the city, ordered stops, and shortlisted alternatives. It also carries the starter reason when the last result was a starter outline. Google permits retaining Place IDs. Fetch names, addresses, hours, prices, dietary evidence, and walking estimates when needed for the new result. [Places caching policy](https://developers.google.com/maps/documentation/places/web-service/policies) · [Place Details API](https://developers.google.com/maps/documentation/places/web-service/place-details) · [Routes caching terms](https://cloud.google.com/maps-platform/terms/maps-service-terms)

## High-level design

- **Frontend.** Next.js and TypeScript render the planner form at `/` and display the itinerary, fallback, and trace.
- **Backend.** Python and FastAPI serve both planning endpoints and share the itinerary and fallback logic. Pydantic validates the request and response models. FastAPI maps request validation errors to the documented HTTP `400` response. Each revision can restore its context from its signed token. [FastAPI request models](https://fastapi.tiangolo.com/tutorial/body/) · [FastAPI validation errors](https://fastapi.tiangolo.com/tutorial/handling-errors/#override-request-validation-exceptions)
- **Hosting.** Vercel Services, currently in beta, deploys both services from this repository under one public domain. Route `/api/plan` and `/api/plan/revise` to FastAPI and page requests to Next.js. [Vercel Services](https://vercel.com/docs/services) · [Services routing](https://vercel.com/docs/services/routing)

```mermaid
flowchart TD
    Form["Next.js planner form"] -->|"Generate"| Validate["FastAPI validates and normalises input"]
    Form -->|"Apply edits"| Revise["Verify token and reuse city, preferences and stop IDs"]
    Validate --> Context["Resolve city and interpret preferences"]
    Context --> Clarify["Ask one clarifying question"]
    Context --> Search["Find activities and nearby food"]
    Context -->|"City lookup unavailable"| Starter["Return a starter plan"]
    Search --> Build["Build and check the itinerary"]
    Revise -->|"Check prior stops first"| Build
    Build --> Planned["Return the named itinerary"]
    Build -->|"Insufficient listing data"| Starter
    Build -->|"Known options cannot fit"| NoPlan["Explain the blocker and suggest a change"]
```

1. **`parseUserPreferences`** validates the body, normalises the duration to minutes, and applies the country, currency, and start-time defaults.
2. **`resolveCity`** confirms the place and search area using Google Geocoding v4. Ask for clarification when the result is ambiguous or the city can't be identified. [Geocoding API v4](https://developers.google.com/maps/documentation/geocoding/geocoding-v4-overview)
3. **`interpretPreferences`** uses one OpenAI Responses API call with structured output to select a pace and up to two activity categories. If the call fails or its output is unusable, use built-in rules based on the supplied preferences. [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) · [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
4. **`findActivities` and `findFood`** use Places Text Search. Search within the resolved city's bounds, then look for food near a suitable activity. Use listing fields for usual opening hours, cost information, and vegetarian evidence. [Places Text Search](https://developers.google.com/maps/documentation/places/web-service/text-search) · [Places data fields](https://developers.google.com/maps/documentation/places/web-service/data-fields)
5. **`buildItinerary`** picks a compact set of stops. Check up to two walking legs with Routes and include those durations in the schedule. For a landmark with unlisted admission, reserve part of the remaining budget as an entry fee cap. Other stops require a numeric price range in the budget currency or evidence of free entry. If a stop or walking leg fails, try a shorter eligible itinerary. Generate fit explanations from the user's preferences and the selected places' attributes. [Routes API](https://developers.google.com/maps/documentation/routes/compute_route_directions)

### Budget and time revisions

| Edit | Reuse | Recheck |
| --- | --- | --- |
| Budget | Confirmed city ID, interpreted preferences, and existing stops as the first candidates. | Fetch current costs and keep the original stops when their upper estimates fit. Try a shorter plan, a saved alternative, or one targeted search if a replacement is needed. |
| Start time or available time | Confirmed city ID, interpreted preferences, and existing stop IDs. | Fetch usual Saturday hours, check walking times as needed, and move or drop stops so visits and transfers fit the new window. |
| Budget and time together | The same context in a single revision. | Fetch each candidate's details once per request and check both limits on the same itinerary. |

When reusing a named itinerary, refresh the listing details by Place ID and validate all hard constraints before returning it. Fetch current city metadata by ID if needed. Use the saved pace and categories for budget and time edits, and search for new candidates only after checking the saved options. If a starter outline lacks usable place context, revise its time blocks and spending caps from the edited inputs. The trace shows which inputs were reused and which checks ran.

## Starter plan fallback

| Condition | Result |
| --- | --- |
| Model times out, and the place data supports a valid itinerary | Return a named itinerary with `mode: "fallback"` and record the model outcome in the trace. |
| A lookup or walking leg fails, and a shorter itinerary still fits | Return the valid shorter itinerary and record the failed step. |
| Listings are sparse, required details are missing, or a provider is unavailable | Return a starter plan with the reason and the checks needed before visiting. Use the starter plan when a sightseeing request would otherwise return only a meal. |
| The city is ambiguous or a mandatory constraint needs clarification | Ask one question and keep the form filled in. |
| Available options are known to conflict with the requested budget, time, or constraints | Return `no_plan` with the blocker and one suggested change. |

A starter plan gives the user time blocks that fit their Saturday window, search links for relevant activities in their city, and suggested spend caps that sum to at most their budget. Show known listings as suggestions with the applicable checks, such as confirming Saturday hours, entry fees, or vegetarian options. When city lookup is unavailable, build the search links from the location the user entered. The UI labels suggested caps as spending limits and shows prices or hours to check alongside the affected step. [Google Maps search links](https://developers.google.com/maps/documentation/urls/get-started)

## Acceptance checks

| Scenario | Expected result |
| --- | --- |
| Bangalore assignment example | From the public UI, **Try example** returns a `planned` result with named Bengaluru stops between 10:00 and 14:00 local time and an estimated upper cost of at most ₹2,000. Food stops have vegetarian evidence, crowd levels are marked unverified, and each stop explains its fit. The trace shows at least three executed functions. |
| Jaipur sightseeing and lunch | For six hours from 10:00, look for walkable landmarks before a vegetarian lunch. Show any unlisted entry fees with separate caps. The listed upper spend and fee caps together stay within budget. |
| Mumbai, Jaipur, and Udupi | Each lookup uses the requested city. Named results use nearby places and show walking time. Sparse data yields a clearly labelled starter plan. |
| Invalid duration or ambiguous city | An invalid duration produces a field error. An ambiguous city produces one clarification prompt. Both preserve the user's other inputs. |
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
