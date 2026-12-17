import unittest
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from main import app
from providers import Providers, request_providers
from test_planner import BANGALORE_EXAMPLE


class RevisionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app.dependency_overrides[request_providers] = lambda: Providers()
        self.addCleanup(app.dependency_overrides.pop, request_providers)
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def fresh(self, **changes):
        response = await self.client.post("/api/plan", json={**BANGALORE_EXAMPLE, **changes})
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def revise(self, token, changes):
        return await self.client.post("/api/plan/revise", json={"revision_token": token, "changes": changes})

    async def test_lower_budget_keeps_stops_and_issues_a_new_token(self):
        original = await self.fresh()
        response = await self.revise(original["revision_token"], {"budget": 1500})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["plan"]["stops"], original["plan"]["stops"])
        self.assertNotEqual(result["revision_token"], original["revision_token"])
        steps = [entry["step"] for entry in result["trace"]]
        self.assertEqual(steps[0], "restore_revision_context")
        self.assertNotIn("interpret_preferences", steps)
        self.assertNotIn("resolve_city", steps)

    async def test_budget_and_duration_can_reduce_the_plan_together(self):
        original = await self.fresh()
        result = (await self.revise(original["revision_token"], {"budget": 0, "available_time": 45})).json()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["plan"]["estimated_cost"]["max"], 0)
        self.assertEqual([stop["name"] for stop in result["plan"]["stops"]], ["Cubbon Park"])
        self.assertLessEqual(result["plan"]["duration_minutes"], 45)

    async def test_later_start_drops_a_stop_that_would_close_mid_visit(self):
        original = await self.fresh()
        revised = await self.revise(original["revision_token"], {"start_time": "17:30", "available_time": "45 minutes"})
        result = revised.json()
        self.assertEqual(revised.status_code, 200)
        self.assertEqual(result["status"], "planned")
        self.assertEqual([stop["name"] for stop in result["plan"]["stops"]], ["Airlines Hotel"])
        self.assertEqual(result["plan"]["stops"][0]["start_time"], "17:30")
        self.assertEqual(result["plan"]["stops"][0]["end_time"], "18:15")

    async def test_starter_outline_can_be_revised_without_named_listings(self):
        original = await self.fresh(city="Udupi")
        result = (await self.revise(original["revision_token"], {"budget": 160, "available_time": 45})).json()
        self.assertEqual(result["status"], "starter_plan")
        steps = result["outline"]["steps"]
        self.assertLessEqual(sum(step["spend_cap"] for step in steps), 160)
        self.assertLessEqual(steps[-1]["end_time"], "10:45")

    async def test_provider_credentials_allow_revisions_across_instances(self):
        openai = {"OPENAI_API_KEY": "openai-test-key"}
        maps = {"GOOGLE_MAPS_API_KEY": "maps-test-key"}
        for credentials in (openai, maps, openai | maps):
            with self.subTest(configured=tuple(credentials)), patch.dict("os.environ", credentials, clear=True):
                with patch("revisions._LOCAL_SIGNING_KEY", b"a" * 32):
                    original = await self.fresh()
                with patch("revisions._LOCAL_SIGNING_KEY", b"b" * 32):
                    revised = await self.revise(original["revision_token"], {"budget": 1500, "available_time": 180})
                self.assertEqual(revised.status_code, 200)
                self.assertEqual(revised.json()["status"], "planned")

    async def test_rotated_provider_credentials_require_a_fresh_plan(self):
        with patch.dict("os.environ", {"GOOGLE_MAPS_API_KEY": "previous-maps-key"}, clear=True):
            original = await self.fresh()
        with patch.dict("os.environ", {"GOOGLE_MAPS_API_KEY": "current-maps-key"}, clear=True):
            invalid = await self.revise(original["revision_token"], {"budget": 1500})
            fresh = await self.fresh()
            revised = await self.revise(fresh["revision_token"], {"budget": 1500})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("revision_token", invalid.json()["field_errors"])
        self.assertEqual(revised.status_code, 200)

    async def test_modified_signature_returns_a_field_error(self):
        token = (await self.fresh())["revision_token"]
        payload, signature = token.split(".")
        tampered = payload + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
        response = await self.revise(tampered, {"budget": 1500})
        self.assertEqual(response.status_code, 400)
        self.assertIn("revision_token", response.json()["field_errors"])
        self.assertEqual(response.json()["trace"], [])

    async def test_token_expiration_returns_410_but_full_generation_still_works(self):
        with patch("revisions.time", return_value=1000):
            original = await self.fresh()
        with patch("revisions.time", return_value=1900):
            expired = await self.revise(original["revision_token"], {"budget": 1500})
            new_plan = await self.fresh()
        self.assertEqual(expired.status_code, 410)
        self.assertEqual(expired.json()["status"], "revision_expired")
        self.assertEqual(expired.json()["trace"], [])
        self.assertEqual(new_plan["status"], "planned")

    async def test_edits_validate_against_the_whole_previous_request(self):
        token = (await self.fresh())["revision_token"]
        for changes, field in (
            ({}, "changes"),
            ({"available_time": 240}, "changes"),
            ({"city": "Mumbai"}, "changes.city"),
            ({"budget": None}, "changes.budget"),
            ({"start_time": "23:00"}, "changes.available_time"),
        ):
            with self.subTest(changes=changes):
                response = await self.revise(token, changes)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json()["field_errors"])
        self.assertEqual((await self.revise(token, {"budget": 1600})).status_code, 200)

    async def test_invalid_revision_explains_the_duration_limit_and_can_be_corrected(self):
        token = (await self.fresh())["revision_token"]
        invalid = await self.revise(token, {"available_time": "26 hours"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["field_errors"], {
            "changes.available_time": "Choose a duration from 30 minutes to 12 hours.",
        })
        corrected = await self.revise(token, {"available_time": "3 hours"})
        self.assertEqual(corrected.status_code, 200)
        self.assertEqual(corrected.json()["plan"]["window_end"], "13:00")
