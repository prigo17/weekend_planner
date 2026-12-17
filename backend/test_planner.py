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
        result = (await self.plan(mood="Anything nice", interests=[], constraints=["step-free throughout"])).json()
        self.assertEqual(result["status"], "needs_input")
        self.assertEqual(result["field"], "constraints")
        self.assertIn("step-free", result["question"])

    async def test_one_interest_question_and_distinct_starters_for_its_answers(self):
        preferences = {"city": "Jaipur", "mood": "Anything nice!", "budget": 500, "available_time": "2 hours"}
        response = await self.plan(**preferences, interests=["Open to suggestions"])
        self.assertEqual(response.status_code, 200)
        question = response.json()
        self.assertEqual(question["status"], "needs_input")
        self.assertEqual(question["field"], "interests")
        self.assertEqual([step["step"] for step in question["trace"]], ["parse_user_preferences", "clarify_interests"])
        self.assertNotIn("revision_token", question)

        for interest, search in (
            ("Sightseeing", "historic landmarks and tourist attractions"),
            ("Outdoor walks", "public parks"),
            ("Museums", "museums and art galleries"),
        ):
            with self.subTest(interest=interest):
                self.assertIn(interest, question["suggested_interests"])
                result = (await self.plan(**preferences, interests=[interest])).json()
                self.assertEqual(result["status"], "starter_plan")
                self.assertIn(search, result["outline"]["steps"][0]["activity"])
                self.assertEqual(result["outline"]["window_end"], "12:00")
                self.assertLessEqual(sum(step["spend_cap"] for step in result["outline"]["steps"]), 500)

    async def test_specific_or_explicitly_open_preferences_plan_without_a_question(self):
        for mood, interests in (
            ("Anything nice", ["A pottery class"]),
            ("Lunch and a walk", []),
            ("Anything nice, ideally a pottery class", []),
            ("Surprise me", []),
        ):
            with self.subTest(mood=mood, interests=interests):
                result = (await self.plan(city="Jaipur", mood=mood, interests=interests)).json()
                self.assertEqual(result["status"], "starter_plan")
                self.assertNotIn("clarify_interests", [step["step"] for step in result["trace"]])

    async def test_surprise_me_bypasses_the_question_and_supports_revisions(self):
        payload = {"city": "Jaipur", "mood": "Something fun", "interests": []}
        question = (await self.plan(**payload)).json()
        self.assertEqual(question["field"], "interests")

        plan = (await self.plan(**payload, skip_interest_question=True)).json()
        self.assertEqual(plan["status"], "starter_plan")
        response = await self.client.post("/api/plan/revise", json={
            "revision_token": plan["revision_token"], "changes": {"budget": 500, "available_time": 90},
        })
        revised = response.json()
        self.assertEqual(revised["status"], "starter_plan")
        self.assertEqual(revised["outline"]["window_end"], "11:30")
        self.assertLessEqual(sum(step["spend_cap"] for step in revised["outline"]["steps"]), 500)

    async def test_invalid_input_gets_field_errors(self):
        for change, field in (
            ({"available_time": "all day"}, "available_time"),
            ({"available_time": 29}, "available_time"),
            ({"available_time": "4 hours", "start_time": "23:00"}, "available_time"),
            ({"budget": True}, "budget"),
            ({"budget": -1}, "budget"),
            ({"country_code": "US"}, "currency"),
            ({"skip_interest_question": "yes"}, "skip_interest_question"),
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
