# Perfect Saturday Planner

[Open the live planner](https://perfect-saturday-planner-iota.vercel.app/)

Plan a Saturday outing around your city, budget, available time, and interests. The planner is designed for Indian cities and defaults to INR. You can enter a different country and currency to plan elsewhere where place data is available.

## What you can do

- Get a walkable itinerary with named stops, local visit times, Maps links, estimated costs, and a reason each stop fits your interests.
- Set a per-person budget and a Saturday time window. The itinerary shows planned and flexible time, plus spending caps for unlisted prices.
- Watch the planner trace update as it drafts a route, checks places, and builds the schedule. If a preference is unclear, answer a focused question or let the planner choose an activity.
- Revise the budget or time after generating a plan. The planner reuses saved stops and rechecks what can fit.

Try **Jaipur** from **10:00** for **6 hours** with a **₹2,000** budget. Enter **Scenic monuments followed by lunch** as your mood, add **monuments, walks, food**, and select **Vegetarian**. After the plan appears, lower the budget or shorten the outing and select **Revise plan**.

## Run locally

Use Python 3.12 or 3.13 with [uv](https://docs.astral.sh/uv/getting-started/installation/) and Node.js 22 or newer with npm.

### Backend

On first setup, copy the example environment file and set the keys you want to use. Then start FastAPI.

```sh
cd backend
cp .env.example .env
uv run --locked --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000
```

| Variable | Purpose |
| --- | --- |
| `OPENAI_API_KEY` | Drafts named itineraries through OpenAI. |
| `OPENAI_MODEL` | Defaults to `gpt-5.4-mini`. |
| `GOOGLE_MAPS_API_KEY` | Resolves cities, verifies places, and checks walking legs. Enable Geocoding v4, Places API (New), and Routes API. |

With both key values empty, Bangalore uses a small demo catalogue and other cities can return a starter outline. With only the OpenAI key configured, the app can return a starter plan with named suggestions. Keep real keys in `backend/.env` for local use or in the Vercel environment for deployment.

### Frontend

In a second terminal from the repository root, install dependencies and start Next.js.

```sh
cd frontend
npm ci
npm run dev -- --hostname 127.0.0.1
```

[Open the local planner](http://127.0.0.1:3000/). The development server forwards `/api/*` to FastAPI on port `8000`.

## How it works

The Next.js frontend sends the outing preferences to the FastAPI backend. OpenAI proposes a route with up to five stops. Google Maps resolves the city, supplies listing details, and checks walking times. The scheduler fits verified stops into the requested window and budget, using listed prices and spending caps for unlisted admission or meal costs. Restaurant selections use listing evidence for vegetarian options when requested. Crowd levels are unverified.

When live data is incomplete or unavailable, the app can return a shorter verified itinerary or a labelled **Starter plan**. A starter plan includes suggested time blocks, spending caps, and links to look up stops, with reminders to confirm opening hours, prices, and travel. If the available options cannot meet a hard constraint, the app explains the blocker and suggests an adjustment.

The application runs on Vercel with separate Next.js and FastAPI services under the same public URL. [Deployment configuration](vercel.json)

## API

| Endpoint | Purpose |
| --- | --- |
| `POST /api/plan` | Generate a plan from the full set of preferences. |
| `POST /api/plan/revise` | Update a plan's budget, start time, or duration using its latest revision token. |

Generate a Jaipur outing with this request.

```json
{
  "city": "Jaipur",
  "budget": 2000,
  "start_time": "10:00",
  "available_time": "6 hours",
  "mood": "Scenic monuments followed by lunch",
  "interests": ["monuments", "walks", "food"],
  "constraints": ["vegetarian"]
}
```

`budget` is a non-negative integer in whole currency units per person. `available_time` takes whole minutes or a duration string from 30 minutes to 12 hours. `start_time` defaults to `10:00` local time. The window must end by Saturday midnight. Set `region` to distinguish cities with the same name, or set `country_code` and `currency` for an international request. Use `skip_interest_question: true` if the user wants the planner to choose an activity.

Lower the budget and shorten the outing with a revision.

```json
{
  "revision_token": "<token from the previous result>",
  "changes": {
    "budget": 1500,
    "available_time": "3 hours"
  }
}
```

Each accepted plan returns a signed revision token that expires after 15 minutes. Revisions start with saved city and place IDs or the saved starter draft, and return a fresh token on success. Generate a new plan if the token expires or if preferences other than budget or time change.

| HTTP | `status` | Response |
| --- | --- | --- |
| `200` | `planned` | Named itinerary and `revision_token`. |
| `200` | `starter_plan` | Starter outline, fallback reason, and `revision_token`. |
| `200` | `needs_input` | One question with the field to clarify and any suggested answers. |
| `200` | `no_plan` | A blocker and a suggested adjustment. |
| `400` | `invalid_input` | Field-level validation errors. |
| `410` | `revision_expired` | The client can submit the current inputs as a new plan. |
| `500` | `server_error` | A user-facing error message. |

Both POST endpoints return JSON by default. Send `Accept: application/x-ndjson` for a live trace. Each line is a `trace` event with a `step` or the final `result` event with the complete response. Validation and expiry errors caught before streaming retain their JSON response and HTTP status. A failure after the stream starts is sent as a final `server_error` result.

## Tests

Run from the repository root after installing frontend dependencies.

```sh
uv run --project backend --locked --no-env-file python -m unittest discover -s backend -v
npm --prefix frontend run build
npm --prefix frontend run typecheck
```

The backend suite uses mock provider responses to cover itinerary generation, fallback behaviour, clarification, live trace delivery, and revisions.

## Development credits

Codex assisted with the project design and implementation. It also helped run automated tests and verify the planning flows in desktop and mobile browsers.
