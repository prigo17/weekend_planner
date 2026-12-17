import json
import unittest

from httpx import ASGITransport, AsyncClient, MockTransport, ReadTimeout, Request, Response

from main import app
from models import clock_minutes
from providers import GoogleMaps, OpenAIPlanner, Providers, request_providers, saturday_hours
from test_planner import BANGALORE_EXAMPLE


PUNE_REQUEST = {**BANGALORE_EXAMPLE, "city": "Pune", "interests": ["food", "walks"]}
SIGHTSEEING_REQUEST = {
    **PUNE_REQUEST,
    "available_time": "6 hours",
    "mood": "Walk around and take photos at scenic places, then have lunch.",
    "interests": ["food", "music", "walks", "monuments"],
}


def city_data(place_id="pune-city", region="Maharashtra"):
    return {
        "placeId": place_id,
        "types": ["locality", "political"],
        "addressComponents": [
            {"types": ["locality"], "longText": "Pune"},
            {"types": ["administrative_area_level_1"], "longText": region},
            {"types": ["country"], "shortText": "IN", "longText": "India"},
        ],
        "viewport": {
            "low": {"latitude": 18.40, "longitude": 73.75},
            "high": {"latitude": 18.60, "longitude": 73.95},
        },
    }


def place_data(food=False):
    place = {
        "id": "sample-cafe" if food else "sample-park",
        "displayName": {"text": "Example Café" if food else "Example Garden"},
        "formattedAddress": "Central Pune, Maharashtra",
        "location": {"latitude": 18.524 if food else 18.52, "longitude": 73.85},
        "businessStatus": "OPERATIONAL",
        "regularOpeningHours": {
            "periods": [{"open": {"day": 6, "hour": 8}, "close": {"day": 6, "hour": 18}}]
        },
    }
    if food:
        place["servesVegetarianFood"] = True
        place["priceRange"] = {
            "startPrice": {"currencyCode": "INR", "units": "120"},
            "endPrice": {"currencyCode": "INR", "units": "280"},
        }
    else:
        place["priceLevel"] = "PRICE_LEVEL_FREE"
    return place


def landmark_data(place_id, name, latitude):
    place = place_data()
    del place["priceLevel"]
    place.update({
        "id": place_id,
        "displayName": {"text": name},
        "location": {"latitude": latitude, "longitude": 73.85},
        "types": ["historical_landmark"],
    })
    return place


def drafted_stop(name, category, minutes, backup=""):
    return {
        "name": name,
        "category": category,
        "visit_minutes": minutes,
        "backup": backup,
        "reason": "This stop fits the requested outing and pace.",
    }


class ProviderPlanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls: list[Request] = []
        self.routing_fails = False
        self.search_error = None
        self.failed_search_prefix = ""
        self.places_time_out = False
        self.model_times_out = False
        self.costs_unknown = False
        self.details_missing = False
        self.park_available = True
        self.draft_override = None
        self.landmarks = [
            landmark_data("example-palace", "Example Palace", 18.520),
            landmark_data("example-fort", "Example Fort", 18.522),
        ]
        self.cities = [city_data()]
        upstream = AsyncClient(transport=MockTransport(self.provider_response))
        self.addAsyncCleanup(upstream.aclose)
        self.providers = Providers(
            maps=GoogleMaps(upstream, "maps-test-placeholder"),
            ai=OpenAIPlanner(upstream, "ai-test-placeholder", "gpt-5.4-mini"),
        )
        app.dependency_overrides[request_providers] = lambda: self.providers
        self.addCleanup(app.dependency_overrides.pop, request_providers)
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    def provider_response(self, request: Request) -> Response:
        self.calls.append(request)
        match request.url.host:
            case "api.openai.com":
                if self.model_times_out:
                    raise ReadTimeout("simulated timeout", request=request)
                preferences = json.loads(json.loads(request.content)["input"])
                stops = self.draft_override
                if stops is None:
                    stops = [drafted_stop("Example Garden", "park", 45)]
                    if "monuments" in preferences["interests"]:
                        stops = [drafted_stop(place["displayName"]["text"], "sightseeing", 60) for place in self.landmarks]
                    stops.append(drafted_stop("Example Café", "food", 45))
                return Response(200, json={
                    "status": "completed",
                    "output": [{
                        "type": "message",
                        "content": [{
                            "type": "output_text",
                            "text": json.dumps({"pace": "gentle", "stops": stops}),
                        }],
                    }],
                })
            case "geocode.googleapis.com":
                if "/v4/geocode/places/" in request.url.path:
                    return Response(200, json=self.cities[0])
                return Response(200, json={"results": self.cities})
            case "places.googleapis.com":
                if self.places_time_out:
                    raise ReadTimeout("simulated Places timeout", request=request)
                if request.method == "GET":
                    if self.details_missing:
                        return Response(404)
                    for landmark in self.landmarks:
                        if request.url.path.endswith("/" + landmark["id"]):
                            return Response(200, json=landmark)
                    return Response(200, json=place_data(food=request.url.path.endswith("sample-cafe")))
                query = json.loads(request.content)["textQuery"]
                if self.search_error and query.startswith(self.failed_search_prefix):
                    status, body = self.search_error
                    return Response(status, json=body)
                if query.startswith("historic landmarks"):
                    return Response(200, json={"places": self.landmarks})
                for landmark in self.landmarks:
                    if query.startswith(landmark["displayName"]["text"] + " in "):
                        return Response(200, json={"places": [landmark]})
                is_food = "vegetarian" in query or query.startswith("Example Café in ")
                if not is_food and not self.park_available:
                    return Response(200, json={"places": []})
                candidate = place_data(food=is_food)
                if self.costs_unknown:
                    candidate.pop("priceLevel", None)
                    candidate.get("priceRange", {}).pop("endPrice", None)
                return Response(200, json={"places": [candidate]})
            case "routes.googleapis.com":
                if self.routing_fails:
                    return Response(503)
                return Response(200, json={"routes": [{"duration": "600s", "distanceMeters": 550}]})
            case _:
                raise AssertionError(f"Unexpected provider host {request.url.host}")

    async def plan(self, request=PUNE_REQUEST):
        response = await self.client.post("/api/plan", json=request)
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def test_live_plan_uses_verified_vegetarian_food_and_walking_time(self):
        result = await self.plan()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["mode"], "ai")
        plan = result["plan"]
        self.assertEqual(plan["source"], "google")
        self.assertEqual(plan["city"]["name"], "Pune")
        self.assertEqual([stop["place_id"] for stop in plan["stops"]], ["sample-park", "sample-cafe"])
        self.assertEqual(plan["stops"][1]["walking_minutes_from_previous"], 10)
        self.assertEqual(plan["estimated_cost"]["max"], 280)
        self.assertNotIn("trade_off", plan)
        geocode = next(call for call in self.calls if call.url.host == "geocode.googleapis.com")
        self.assertEqual(geocode.extensions["timeout"]["connect"], 6.0)
        self.assertEqual(geocode.extensions["timeout"]["read"], 3.0)
        lookups = [call for call in self.calls if call.url.host == "places.googleapis.com"]
        self.assertEqual(len(lookups), 2)
        self.assertEqual(lookups[0].extensions["timeout"]["connect"], 6.0)
        self.assertEqual(lookups[0].extensions["timeout"]["read"], 3.0)
        self.assertIn("servesVegetarianFood", lookups[1].headers["X-Goog-FieldMask"])
        self.assertIn("locationRestriction", json.loads(lookups[1].content))
        model_call = next(call for call in self.calls if call.url.host == "api.openai.com")
        model_input = json.loads(model_call.content)
        self.assertFalse(model_input["store"])
        self.assertEqual(model_input["model"], "gpt-5.4-mini")
        self.assertEqual(json.loads(model_input["input"])["available_time"], 240)
        self.assertTrue(any(step["step"] == "verify_drafted_places" for step in result["trace"]))

    async def test_model_timeout_still_produces_a_named_plan(self):
        self.model_times_out = True
        result = await self.plan()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["mode"], "fallback")
        self.assertEqual(result["fallback_reason"], "model_timeout")
        draft = next(step for step in result["trace"] if step["step"] == "draft_itinerary")
        self.assertEqual(draft["summary"], "The draft timed out. Used the built-in planning rules.")

    async def test_failed_walking_route_still_produces_a_valid_single_stop(self):
        self.routing_fails = True
        result = await self.plan()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(len(result["plan"]["stops"]), 1)
        self.assertTrue(any(step["step"] == "check_walking_routes" and step["status"] == "warning" for step in result["trace"]))
        self.assertIn("the walking checks changed which stops could fit together", result["plan"]["trade_off"])

    async def test_unbounded_prices_get_a_starter_outline_with_listing_link(self):
        self.model_times_out = True
        self.costs_unknown = True
        result = await self.plan()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "sparse_data")
        self.assertEqual(result["outline"]["steps"][0]["suggested_place"]["name"], "Example Garden")

    async def test_landmarks_with_unlisted_fees_are_scheduled_before_lunch(self):
        result = await self.plan(SIGHTSEEING_REQUEST)
        self.assertEqual(result["status"], "planned")
        plan = result["plan"]
        stops = plan["stops"]
        self.assertCountEqual([stop["name"] for stop in stops[:2]], ["Example Palace", "Example Fort"])
        self.assertEqual(stops[2]["place_id"], "sample-cafe")
        self.assertGreaterEqual(clock_minutes(stops[2]["start_time"]), 12 * 60)
        self.assertEqual([stop["walking_minutes_from_previous"] for stop in stops], [0, 10, 10])
        self.assertEqual(plan["estimated_cost"], {"min": 120, "max": 2000})
        for stop in stops[:2]:
            self.assertEqual(stop["entry_fee_cap"], 860)
            self.assertEqual(stop["estimated_cost"], {"min": 0, "max": 860})
            self.assertIn("Confirm that admission", stop["why_it_fits"])
        self.assertNotIn("entry_fee_cap", stops[2])
        self.assertEqual(stops[2]["estimated_cost"], {"min": 120, "max": 280})
        self.assertEqual(plan["estimated_cost"]["max"], sum(s["estimated_cost"]["max"] for s in stops))
        self.assertTrue(any(step["step"] == "check_entry_fees" for step in result["trace"]))
        lookups = [call for call in self.calls if call.url.path.endswith(":searchText")]
        self.assertLessEqual(len(lookups), 5)
        queries = {json.loads(call.content)["textQuery"].split(" in ")[0] for call in lookups}
        self.assertTrue({"Example Palace", "Example Fort", "Example Café"} <= queries)
        routes = [call for call in self.calls if call.url.host == "routes.googleapis.com"]
        self.assertEqual(len(routes), 2)
        self.assertTrue(all(call.extensions["timeout"]["connect"] == 6.0 for call in routes))
        self.assertTrue(all(call.extensions["timeout"]["read"] == 3.0 for call in routes))

    async def test_revisions_rebudget_entry_fees_and_respect_a_shorter_window(self):
        original = await self.plan(SIGHTSEEING_REQUEST)
        self.calls.clear()
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": original["revision_token"], "changes": {"budget": 1500}}
        )
        self.assertEqual(response.status_code, 200)
        revised = response.json()
        self.assertEqual(revised["status"], "planned")
        revised_stops = revised["plan"]["stops"]
        self.assertEqual([s["place_id"] for s in revised_stops], [s["place_id"] for s in original["plan"]["stops"]])
        self.assertEqual(revised["plan"]["estimated_cost"]["max"], 1500)
        self.assertEqual([s.get("entry_fee_cap") for s in revised_stops], [610, 610, None])
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": revised["revision_token"], "changes": {"available_time": 90}}
        )
        self.assertEqual(response.status_code, 200)
        shorter = response.json()
        self.assertEqual(shorter["status"], "planned")
        self.assertEqual(len(shorter["plan"]["stops"]), 1)
        self.assertLessEqual(clock_minutes(shorter["plan"]["stops"][0]["end_time"]), 11 * 60 + 30)
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": shorter["revision_token"], "changes": {"available_time": 360}}
        )
        self.assertEqual(response.status_code, 200)
        expanded = response.json()
        self.assertEqual(expanded["status"], "planned")
        self.assertEqual([s["place_id"] for s in expanded["plan"]["stops"]], [s["place_id"] for s in revised_stops])
        self.assertFalse(any(call.url.host == "api.openai.com" or call.url.path.endswith(":searchText") for call in self.calls))

    async def test_model_order_and_visit_lengths_fill_the_window_after_verification(self):
        self.draft_override = [
            drafted_stop("Example Fort", "sightseeing", 55),
            drafted_stop("Example Palace", "sightseeing", 80),
            drafted_stop("Example Café", "food", 55),
        ]
        result = await self.plan({**SIGHTSEEING_REQUEST, "available_time": 240})
        self.assertEqual(result["status"], "planned")
        plan = result["plan"]
        self.assertEqual([stop["name"] for stop in plan["stops"]], ["Example Fort", "Example Palace", "Example Café"])
        self.assertEqual([stop["start_time"] for stop in plan["stops"]], ["10:00", "11:05", "12:35"])
        self.assertEqual(plan["scheduled_minutes"], 210)
        self.assertEqual(plan["window_end"], "14:00")

    async def test_a_mismatched_map_result_is_replaced_by_a_verified_backup(self):
        self.draft_override = [
            drafted_stop("Unlisted Landmark", "sightseeing", 90, backup="Example Fort"),
            drafted_stop("Example Café", "food", 45),
        ]
        result = await self.plan(SIGHTSEEING_REQUEST)
        self.assertEqual(result["status"], "planned")
        self.assertEqual([s["name"] for s in result["plan"]["stops"]], ["Example Fort", "Example Café"])
        self.assertTrue(any(call.url.path.endswith(":searchText") and "Example Fort" in json.loads(call.content)["textQuery"] for call in self.calls))

    async def test_disconnected_draft_gets_a_verified_nearby_stop(self):
        self.landmarks.append(landmark_data("outlying-palace", "Outlying Palace", 18.58))
        self.draft_override = [
            drafted_stop("Example Palace", "sightseeing", 60),
            drafted_stop("Outlying Palace", "sightseeing", 65),
            drafted_stop("Example Café", "food", 55),
        ]
        result = await self.plan({**SIGHTSEEING_REQUEST, "available_time": 240})
        self.assertEqual(result["status"], "planned")
        self.assertEqual([s["name"] for s in result["plan"]["stops"]], ["Example Palace", "Example Fort", "Example Café"])
        self.assertTrue(any(step["step"] == "repair_draft_area" for step in result["trace"]))

    async def test_a_verified_vegetarian_meal_with_unlisted_prices_has_a_meal_cap(self):
        self.costs_unknown = True
        result = await self.plan()
        self.assertEqual(result["status"], "planned")
        garden, meal = result["plan"]["stops"]
        self.assertEqual(garden["entry_fee_cap"], 1000)
        self.assertEqual(meal["meal_budget_cap"], 1000)
        self.assertIn("Check menu prices", meal["why_it_fits"])
        self.assertEqual(result["plan"]["estimated_cost"]["max"], 2000)

    async def test_unverified_landmark_hours_or_zero_budget_get_a_starter(self):
        self.park_available = False
        with self.subTest("zero budget cannot reserve an entry fee"):
            result = await self.plan({**SIGHTSEEING_REQUEST, "budget": 0})
            self.assertEqual(result["status"], "starter_plan")
            self.assertEqual([step["spend_cap"] for step in result["outline"]["steps"]], [0])
        with self.subTest("missing hours cannot yield a restaurant-only itinerary"):
            for landmark in self.landmarks:
                del landmark["regularOpeningHours"]
            result = await self.plan(SIGHTSEEING_REQUEST)
            self.assertEqual(result["status"], "starter_plan")
            self.assertEqual(result["reason"], "sparse_data")
            activity, lunch = result["outline"]["steps"]
            self.assertEqual(activity["suggested_place"]["name"], "Example Palace")
            self.assertEqual(lunch["suggested_place"]["name"], "Example Café")
            self.assertEqual(lunch["start_time"], "12:00")

    async def test_places_outage_gets_a_starter_outline(self):
        self.search_error = (503, {})
        result = await self.plan()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "lookup_unavailable")
        self.assertIn("Pune", result["outline"]["location"])
        self.assertEqual(result["outline"]["source"], "ai")

    async def test_daily_places_quota_stops_backup_and_fallback_searches(self):
        self.search_error = (429, {"error": {"details": [
            {"metadata": {"quota_limit": "SearchTextRequestPerDayPerProject"}},
        ]}})
        self.draft_override = [
            drafted_stop("Example Garden", "park", 60, "Backup Garden"),
            drafted_stop("Example Café", "food", 45, "Backup Café"),
        ]
        result = await self.plan()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "places_quota_exhausted")
        self.assertEqual(result["outline"]["source"], "ai")
        searches = [call for call in self.calls if call.url.path.endswith(":searchText")]
        self.assertEqual(len(searches), 1)
        self.assertTrue(json.loads(searches[0].content)["textQuery"].startswith("Example Garden in "))
        self.assertTrue(any(step["step"] == "places_search_limit" for step in result["trace"]))

    async def test_daily_places_quota_keeps_a_verified_partial_plan(self):
        self.search_error = (429, {"error": {"details": [
            {"metadata": {"quota_limit": "SearchTextRequestPerDayPerProject"}},
        ]}})
        self.failed_search_prefix = "Example Café in "
        result = await self.plan()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["fallback_reason"], "places_quota_exhausted")
        self.assertEqual([stop["name"] for stop in result["plan"]["stops"]], ["Example Garden"])

    async def test_non_daily_places_rate_limit_is_not_labelled_as_daily_quota(self):
        self.search_error = (429, {"error": {"details": [
            {"metadata": {"quota_limit": "SearchTextRequestPerMinutePerProject"}},
        ]}})
        result = await self.plan()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "lookup_unavailable")

    async def test_places_timeout_has_its_own_fallback_reason(self):
        self.places_time_out = True
        result = await self.plan()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "lookup_timeout")
        self.assertEqual(result["outline"]["source"], "ai")

    async def test_ai_only_starter_can_be_revised_without_calling_providers_again(self):
        self.providers = Providers(ai=self.providers.ai)
        self.draft_override = [
            drafted_stop("Example Palace", "sightseeing", 60),
            drafted_stop("Example Café", "food", 45),
            drafted_stop("Example Fort", "sightseeing", 60),
        ]
        result = await self.plan(SIGHTSEEING_REQUEST)
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "lookup_unavailable")
        outline = result["outline"]
        self.assertEqual(outline["source"], "ai")
        self.assertEqual([step["activity"] for step in outline["steps"]], ["Example Palace", "Example Café", "Example Fort"])
        self.assertEqual(outline["steps"][1]["start_time"], "12:00")
        self.assertIn("Confirm the menu has vegetarian options.", outline["steps"][1]["checks"])
        self.assertTrue(all("Pune" in step["search_url"] for step in outline["steps"]))
        self.assertIn("the draft did not include a matching stop", outline["trade_off"])
        trace = {step["step"]: step["summary"] for step in result["trace"]}
        self.assertEqual(trace["draft_itinerary"], "Drafted a route with 3 stops and suggested visit lengths.")
        self.assertEqual(trace["build_starter_plan"], "Used the draft to suggest stops, visit times and spending caps.")
        self.assertEqual([call.url.host for call in self.calls], ["api.openai.com"])

        self.calls.clear()
        response = await self.client.post("/api/plan/revise", json={
            "revision_token": result["revision_token"],
            "changes": {"budget": 500, "available_time": "3 hours"},
        })
        self.assertEqual(response.status_code, 200)
        revised = response.json()
        self.assertEqual(revised["outline"]["source"], "ai")
        self.assertEqual(revised["trace"][0]["summary"], "Reused your preferences and saved stops for the budget or time edit.")
        self.assertEqual((revised["outline"]["window_start"], revised["outline"]["window_end"]), ("10:00", "13:00"))
        steps = revised["outline"]["steps"]
        self.assertEqual([step["activity"] for step in steps], ["Example Palace", "Example Café"])
        self.assertLessEqual(sum(step["spend_cap"] for step in steps), 500)
        self.assertLessEqual(steps[-1]["end_time"], "13:00")
        self.assertEqual(self.calls, [])

        response = await self.client.post("/api/plan/revise", json={
            "revision_token": revised["revision_token"],
            "changes": {"available_time": "1 hour"},
        })
        self.assertEqual(response.status_code, 200)
        shortened = response.json()["outline"]
        self.assertEqual((shortened["window_start"], shortened["window_end"]), ("10:00", "11:00"))
        self.assertEqual([step["activity"] for step in shortened["steps"]], ["Example Palace"])
        self.assertTrue(shortened["trade_off"].startswith("Lunch was left out because this outing ends by noon."))
        self.assertIn("A music stop and an outdoor walk were left out because", shortened["trade_off"])
        self.assertEqual(self.calls, [])

    async def test_ai_only_starter_respects_zero_budget_and_midnight_boundary(self):
        self.providers = Providers(ai=self.providers.ai)
        result = await self.plan({**PUNE_REQUEST, "budget": 0, "start_time": "23:30", "available_time": 30})
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["outline"]["source"], "ai")
        steps = result["outline"]["steps"]
        self.assertEqual([step["activity"] for step in steps], ["Example Garden"])
        self.assertEqual((steps[0]["start_time"], steps[0]["end_time"], steps[0]["spend_cap"]), ("23:30", "24:00", 0))

    async def test_vague_request_asks_before_contacting_providers(self):
        request = {**PUNE_REQUEST, "mood": "Anything nice", "interests": []}
        question = await self.plan(request)
        self.assertEqual(question["status"], "needs_input")
        self.assertEqual(question["field"], "interests")
        self.assertEqual(self.calls, [])

        plan = await self.plan({**request, "skip_interest_question": True})
        self.assertEqual(plan["status"], "planned")
        model_call = next(call for call in self.calls if call.url.host == "api.openai.com")
        preferences = json.loads(json.loads(model_call.content)["input"])
        self.assertEqual(preferences["interests"], [])
        self.assertNotIn("skip_interest_question", preferences)

    async def test_ambiguous_city_offers_choices_before_searching(self):
        self.cities.append(city_data(place_id="other-city", region="Example region"))
        result = await self.plan()
        self.assertEqual(result["status"], "needs_input")
        self.assertEqual(len(result["choices"]), 2)
        self.assertFalse(any(call.url.host == "places.googleapis.com" for call in self.calls))

    async def test_budget_revision_refreshes_stops_by_id_without_model_or_text_search(self):
        original = await self.plan()
        self.calls.clear()
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": original["revision_token"], "changes": {"budget": 1500}}
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["plan"]["stops"], original["plan"]["stops"])
        self.assertFalse(any(call.url.host == "api.openai.com" for call in self.calls))
        self.assertFalse(any(call.url.path.endswith(":searchText") for call in self.calls))
        details = [call.url.path for call in self.calls if call.url.host == "places.googleapis.com"]
        self.assertCountEqual(details, ["/v1/places/sample-park", "/v1/places/sample-cafe"])
        city = next(call for call in self.calls if call.url.path.endswith("/places/pune-city"))
        self.assertEqual(city.extensions["timeout"]["connect"], 6.0)

    async def test_missing_saved_stops_trigger_at_most_one_replacement_search(self):
        original = await self.plan()
        self.details_missing = True
        self.calls.clear()
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": original["revision_token"], "changes": {"budget": 1500}}
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(len(result["plan"]["stops"]), 1)
        self.assertEqual(sum(call.url.path.endswith(":searchText") for call in self.calls), 1)
        self.assertFalse(any(call.url.host == "api.openai.com" for call in self.calls))

    async def test_a_draft_is_requested_only_after_the_saved_route_and_local_replacement_fail(self):
        original = await self.plan()
        self.details_missing = True
        self.park_available = False
        self.draft_override = [
            drafted_stop("Example Palace", "sightseeing", 60),
            drafted_stop("Example Café", "food", 45),
        ]
        self.calls.clear()
        response = await self.client.post(
            "/api/plan/revise", json={"revision_token": original["revision_token"], "changes": {"budget": 1500}}
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual([stop["name"] for stop in result["plan"]["stops"]], ["Example Palace", "Example Café"])
        self.assertTrue(any(step["step"] == "redraft_after_revision" for step in result["trace"]))
        self.assertEqual(sum(call.url.host == "api.openai.com" for call in self.calls), 1)


class OpeningHoursTests(unittest.TestCase):
    def test_overnight_hours_are_clipped_to_local_saturday(self):
        hours = {
            "periods": [
                {"open": {"day": 5, "hour": 20}, "close": {"day": 6, "hour": 2}},
                {"open": {"day": 6, "hour": 20}, "close": {"day": 0, "hour": 2}},
            ]
        }
        self.assertEqual(saturday_hours(hours), ((0, 120), (1200, 1440)))

    def test_always_open_is_distinct_from_missing_hours(self):
        self.assertIsNone(saturday_hours(None))
        self.assertEqual(saturday_hours({"periods": [{"open": {"day": 0, "hour": 0}}]}), ((0, 1440),))
