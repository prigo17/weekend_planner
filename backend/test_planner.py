import unittest

from httpx import ASGITransport, AsyncClient

from main import app
from models import clock_minutes
from providers import Providers, request_providers


BANGALORE_EXAMPLE = {
    "city": "Bangalore",
    "budget": 2000,
    "available_time": "4 hours",
    "mood": "tired but wants to do something fun",
    "interests": ["food", "music", "walks"],
    "constraints": ["vegetarian", "avoid crowded places"],
}


class FullPlanTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app.dependency_overrides[request_providers] = lambda: Providers()
        self.addCleanup(app.dependency_overrides.pop, request_providers)
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def plan(self, **changes):
        return await self.client.post("/api/plan", json={**BANGALORE_EXAMPLE, **changes})

    async def test_assignment_example_has_a_timely_vegetarian_itinerary_and_trace(self):
        response = await self.plan()
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["mode"], "fallback")
        draft = next(step for step in result["trace"] if step["step"] == "draft_itinerary")
        self.assertEqual(draft["status"], "warning")
        self.assertEqual(draft["summary"], "A draft was unavailable. Used the built-in planning rules.")
        plan = result["plan"]
        self.assertEqual(plan["city"]["name"], "Bengaluru")
        self.assertEqual(plan["currency"], "INR")
        self.assertEqual([s["name"] for s in plan["stops"]], ["Cubbon Park", "Airlines Hotel"])
        self.assertIn("vegetarian", plan["stops"][1]["why_it_fits"])
        self.assertEqual(plan["scheduled_minutes"], 105)
        self.assertEqual((plan["window_start"], plan["window_end"]), ("10:00", "14:00"))
        self.assertIn("A music stop was left out", plan["trade_off"])
        self.assertLessEqual(plan["estimated_cost"]["max"], 2000)
        self.assertEqual(plan["estimated_cost"]["max"], sum(s["estimated_cost"]["max"] for s in plan["stops"]))
        previous_end = 600
        for stop in plan["stops"]:
            self.assertGreaterEqual(clock_minutes(stop["start_time"]), previous_end + stop["walking_minutes_from_previous"])
            self.assertLessEqual(clock_minutes(stop["end_time"]), 840)
            self.assertTrue(stop["why_it_fits"])
            previous_end = clock_minutes(stop["end_time"])
        self.assertGreaterEqual(len({step["step"] for step in result["trace"]}), 3)

    async def test_zero_budget_keeps_only_a_free_visit(self):
        result = (await self.plan(budget=0)).json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["plan"]["estimated_cost"], {"min": 0, "max": 0})
        self.assertEqual([s["name"] for s in result["plan"]["stops"]], ["Cubbon Park"])
        self.assertIn("A meal was left out because adding it to these stops would exceed your budget", result["plan"]["trade_off"])

    async def test_a_closed_activity_explains_why_only_food_fits(self):
        result = (await self.plan(start_time="18:00", available_time="90 minutes", interests=["walks", "food"])).json()
        self.assertEqual([stop["name"] for stop in result["plan"]["stops"]], ["Airlines Hotel"])
        self.assertIn("An outdoor walk was left out because the listed hours and visit lengths", result["plan"]["trade_off"])

    async def test_short_window_keeps_a_single_visit(self):
        result = (await self.plan(city="Bengaluru", available_time=30)).json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(len(result["plan"]["stops"]), 1)
        self.assertLessEqual(result["plan"]["duration_minutes"], 30)

    async def test_closed_stops_produce_an_actionable_no_plan(self):
        result = (await self.plan(start_time="22:00", available_time="1 hour")).json()
        self.assertEqual(result["status"], "no_plan")
        self.assertEqual(result["field"], "available_time")
        self.assertTrue(result["next_step"])

    async def test_outside_demo_city_receives_a_bounded_starter(self):
        result = (await self.plan(city="Udupi", budget=500, available_time="90 minutes")).json()
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["reason"], "lookup_unavailable")
        outline = result["outline"]
        self.assertTrue(outline["location"].startswith("Udupi"))
        self.assertEqual((outline["window_start"], outline["window_end"]), ("10:00", "11:30"))
        self.assertLessEqual(sum(s["spend_cap"] for s in outline["steps"]), 500)
        for step in outline["steps"]:
            self.assertIn("Udupi", step["search_url"])
            self.assertLessEqual(clock_minutes(step["end_time"]), 690)
            self.assertTrue(step["checks"])

    async def test_unsupported_constraint_gets_a_focused_question(self):
        result = (await self.plan(constraints=["step-free throughout"])).json()
        self.assertEqual(result["status"], "needs_input")
        self.assertEqual(result["field"], "constraints")
        self.assertIn("step-free", result["question"])

    async def test_invalid_input_gets_field_errors(self):
        for change, field in (
            ({"available_time": "all day"}, "available_time"),
            ({"available_time": 29}, "available_time"),
            ({"available_time": "4 hours", "start_time": "23:00"}, "available_time"),
            ({"budget": True}, "budget"),
            ({"budget": -1}, "budget"),
            ({"country_code": "US"}, "currency"),
        ):
            with self.subTest(change=change):
                response = await self.plan(**change)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json()["field_errors"])

    async def test_full_plan_errors_explain_how_to_correct_the_input(self):
        for changes, field, message in (
            ({"available_time": "29 minutes"}, "available_time", "Choose a duration from 30 minutes to 12 hours."),
            ({"available_time": "26 hours"}, "available_time", "Choose a duration from 30 minutes to 12 hours."),
            ({"available_time": "4 hours", "start_time": "23:00"}, "available_time", "Choose a start and duration that finish by Saturday midnight."),
            ({"country_code": "1N"}, "country_code", "Enter a two-letter country code, such as IN."),
            ({"currency": "IN"}, "currency", "Enter a three-letter currency code, such as INR."),
            ({"budget": -1}, "budget", "Enter a whole-number budget of zero or more."),
        ):
            with self.subTest(changes=changes):
                response = await self.plan(**changes)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["field_errors"][field], message)

    async def test_malformed_json_returns_normal_error_shape(self):
        response = await self.client.post("/api/plan", content="{", headers={"content-type": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["status"], "invalid_input")
        self.assertIn("_request", response.json()["field_errors"])
