import asyncio
import json
import unittest
from unittest.mock import Mock, patch

from httpx import ASGITransport, AsyncClient

from main import TRACE_MEDIA_TYPE, app
from models import DraftStop, ItineraryDraft
from providers import OpenAIPlanner, Providers, request_providers
from test_planner import BANGALORE_EXAMPLE


class TraceStreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.providers = Providers()
        app.dependency_overrides[request_providers] = lambda: self.providers
        self.addCleanup(app.dependency_overrides.pop, request_providers)
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    def gate_draft(self):
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def draft(_request):
            started.set()
            try:
                await release.wait()
                return ItineraryDraft(pace="steady", stops=[DraftStop(
                    name="Example Palace", category="sightseeing", visit_minutes=60,
                    backup="", reason="Visit a historic landmark at a relaxed pace.",
                )])
            finally:
                finished.set()

        provider = Mock(spec=OpenAIPlanner)
        provider.draft.side_effect = draft
        self.providers = Providers(ai=provider)
        return started, release, finished

    def open_generation_stream(self):
        # HTTPX's ASGI transport buffers the body. Observe ASGI sends to prove a step was flushed early.
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        data = json.dumps({**BANGALORE_EXAMPLE, "city": "Jaipur"}).encode()
        incoming.put_nowait({"type": "http.request", "body": data})
        scope = {
            "type": "http", "asgi": {"spec_version": "2.3"}, "http_version": "1.1",
            "method": "POST", "path": "/api/plan", "query_string": b"", "scheme": "http",
            "headers": [(b"content-type", b"application/json"), (b"accept", TRACE_MEDIA_TYPE.encode())],
        }
        task = asyncio.create_task(app(scope, incoming.get, outgoing.put))

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop)
        return task, incoming, outgoing

    async def read_first_step(self, outgoing):
        start = await asyncio.wait_for(outgoing.get(), 2)
        self.assertEqual(start["status"], 200)
        self.assertEqual(dict(start["headers"])[b"content-type"].decode(), TRACE_MEDIA_TYPE)
        message = await asyncio.wait_for(outgoing.get(), 2)
        self.assertTrue(message["more_body"])
        step = json.loads(message["body"])
        self.assertEqual(step["type"], "trace")
        self.assertEqual(step["step"]["step"], "parse_user_preferences")
        return step

    async def test_the_first_step_is_sent_while_generation_is_blocked(self):
        started, release, finished = self.gate_draft()
        task, _, outgoing = self.open_generation_stream()
        await asyncio.wait_for(started.wait(), 2)
        events = [await self.read_first_step(outgoing)]
        self.assertFalse(finished.is_set())
        self.assertTrue(outgoing.empty())

        release.set()
        await asyncio.wait_for(task, 2)
        while not outgoing.empty():
            message = outgoing.get_nowait()
            if message["body"]:
                events.append(json.loads(message["body"]))
        self.assertEqual(events[-1]["type"], "result")
        result = events[-1]["result"]
        self.assertEqual(result["status"], "starter_plan")
        self.assertEqual(result["outline"]["steps"][0]["activity"], "Example Palace")
        self.assertEqual([event["step"] for event in events[:-1]], result["trace"])
        self.assertTrue(result["revision_token"])

    async def test_disconnect_cancels_the_running_draft(self):
        started, release, finished = self.gate_draft()
        task, incoming, outgoing = self.open_generation_stream()
        await asyncio.wait_for(started.wait(), 2)
        await self.read_first_step(outgoing)
        incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(task, 2)
        self.assertTrue(finished.is_set())
        self.assertFalse(release.is_set())

    async def test_revision_stream_returns_the_full_result_and_validates_before_streaming(self):
        headers = {"Accept": TRACE_MEDIA_TYPE}
        original = (await self.client.post("/api/plan", json=BANGALORE_EXAMPLE)).json()
        token = original["revision_token"]
        for endpoint, payload, field in (
            ("/api/plan", {**BANGALORE_EXAMPLE, "available_time": "26 hours"}, "available_time"),
            ("/api/plan/revise", {"revision_token": token, "changes": {"available_time": "26 hours"}}, "changes.available_time"),
        ):
            with self.subTest(endpoint=endpoint):
                response = await self.client.post(endpoint, headers=headers, json=payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.headers["content-type"], "application/json")
                self.assertIn(field, response.json()["field_errors"])

        response = await self.client.post("/api/plan/revise", headers=headers, json={
            "revision_token": token, "changes": {"available_time": "3 hours"},
        })
        self.assertEqual(response.headers["content-type"], TRACE_MEDIA_TYPE)
        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(events[0]["step"]["step"], "restore_revision_context")
        self.assertEqual(events[-1]["type"], "result")
        result = events[-1]["result"]
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["plan"]["window_end"], "13:00")
        self.assertNotEqual(result["revision_token"], token)
        self.assertEqual([event["step"] for event in events[:-1]], result["trace"])

    async def test_failure_after_streaming_starts_returns_a_safe_terminal_event(self):
        async def fail(_request, _providers, trace):
            trace.add("parse_user_preferences", "Read the requested window.")
            raise RuntimeError("Internal provider detail")

        with patch("main.generate_plan", fail), self.assertLogs("main", level="ERROR"):
            response = await self.client.post(
                "/api/plan", headers={"Accept": TRACE_MEDIA_TYPE}, json=BANGALORE_EXAMPLE,
            )
        self.assertEqual(response.status_code, 200)
        step, end = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(end["type"], "result")
        self.assertEqual(end["result"]["status"], "server_error")
        self.assertEqual(end["result"]["trace"], [step["step"]])
        self.assertNotIn("Internal provider detail", response.text)
