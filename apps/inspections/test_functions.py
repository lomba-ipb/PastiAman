import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from integrations import gemini

from .agent import execute_presell_step, plan_presell_progress, resume_presell_inspection
from .schemas import PresellProgress
from .test_agent import DETAIL, SCRATCH, guided
from .test_gemini import SOLE, MockGeminiTestCase, assessments


class InspectionFunctionTests(MockGeminiTestCase):
    def execute(self, photo):
        return execute_presell_step("shoes", [photo], {}, Mock(return_value=self.photo))

    def assert_tools(self, record, required):
        body = json.loads(self.requests[-1].content)
        self.assertNotIn("response_format", set(body))
        self.assertFalse(body["store"])
        allowed = body["generation_config"]["tool_choice"]["allowed_tools"]
        self.assertEqual(allowed["mode"], "any")
        self.assertCountEqual(allowed["tools"], [record, "request_view"])
        self.assertCountEqual([t["name"] for t in body["tools"]], allowed["tools"])
        for tool in body["tools"]:
            self.assertEqual(tool["type"], "function")
            self.assertCountEqual(tool["parameters"]["required"], required)
            self.assertFalse(tool["parameters"]["additionalProperties"])

    def test_guided_call_records_only_the_authorized_photo(self):
        self.function_name = "record_view_observations"
        self.answer["defects"] = [SCRATCH.model_dump()]
        run = self.execute(guided("sole"))
        self.assert_tools(self.function_name, self.answer.keys())
        self.assertEqual(run.step.function_name, self.function_name)
        self.assertEqual(run.step.tool, "inspect_photo_view")
        self.assertEqual(run.plan.defects_by_evidence, {"photo-sole": (SCRATCH,)})
        self.assertFalse(b"photo-sole" in self.requests[0].content)
        self.assertEqual(len(self.requests), 1)

    def test_closeup_function_cannot_supply_guided_coverage(self):
        self.function_name = "record_closeup_observations"
        self.answer = dict(
            item_visible=True, detail_clear=True, observation="Sol terlepas.",
            defects=[SCRATCH.model_dump() | {"type": "SEPARATION"}],
        )
        run = self.execute(DETAIL)
        self.assert_tools(self.function_name, self.answer.keys())
        self.assertEqual(run.step.function_name, self.function_name)
        self.assertEqual(run.plan.defects_by_evidence["detail"][0].type, "SEPARATION")
        self.assertEqual(run.plan.sufficient_views, 0)
        self.function_name = "record_view_observations"
        self.assertEqual(self.execute(DETAIL).step.error_code, "INVALID_PROVIDER_RESPONSE")

    def test_request_view_requires_an_independent_retake_reason(self):
        self.function_name = "request_view"
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()
        self.answer.update(regions=assessments(SOLE, HEEL_TREAD="MISSING"))
        run = self.execute(guided("sole"))
        self.assertEqual(run.step.function_name, "request_view")
        self.assertEqual(run.step.retake_reason, "INCOMPLETE_VIEW")
        self.assertEqual(run.plan.retakes[0].evidence_id, "photo-sole")
        self.answer = dict(item_visible=True, detail_clear=False, observation="Detail tertutup.", defects=[])
        run = self.execute(DETAIL)
        self.assertEqual(run.step.function_name, "request_view")
        self.assertEqual(run.step.retake_reason, "UNCLEAR_VIEW")
        self.answer["detail_clear"] = True
        self.assertEqual(self.execute(DETAIL).step.error_code, "INVALID_PROVIDER_RESPONSE")

    def test_invalid_or_ambiguous_calls_fail_without_fallback_or_findings(self):
        call = dict(type="function_call", id="c1", name="record_view_observations", arguments=self.answer)
        text = {"type": "model_output", "content": [{"type": "text", "text": json.dumps(self.answer)}]}
        for steps in (
            [], [text], [call, text], [call, call], [call, None], [call | {"id": ""}],
            [call | {"name": "approve_deal"}], [call | {"name": "record_closeup_observations"}],
            [call | {"name": []}], [call | {"arguments": None}], [call | {"arguments": []}],
            [call | {"arguments": json.dumps(self.answer)}],
            [call | {"arguments": self.answer | {"evidence_id": "foreign"}}],
            [call | {"arguments": self.answer | {"function_name": "request_view"}}],
        ):
            with self.subTest(steps=steps):
                self.requests.clear()
                self.raw_body = json.dumps({"status": "requires_action", "steps": steps}).encode()
                run = self.execute(guided("sole"))
                self.assertEqual(run.step.error_code, "INVALID_PROVIDER_RESPONSE")
                self.assertIsNone(run.step.function_name)
                self.assertEqual(run.plan.defect_count, 0)
                self.assertFalse(run.plan.retakes)
                self.assertEqual(len(self.requests), 1)
                self.assertNotIn("foreign", run.model_dump_json())

    def test_interaction_errors_and_missing_call_id_block_dispatch(self):
        call = dict(type="function_call", name="record_view_observations", arguments=self.answer)
        valid = call | {"id": "c1"}
        error = {"code": 13, "message": "private"}
        for body in ({"steps": [call]}, {"steps": [valid], "errors": [error]}, {"steps": [valid], "error": error}):
            with self.subTest(body=body):
                self.raw_body = json.dumps({"status": "requires_action", **body}).encode()
                with self.assertRaises(gemini.InvalidGeminiResponse):
                    self.inspect()

    def test_completed_call_can_include_thought_metadata_without_storing_it(self):
        steps = [
            {"type": "thought", "signature": "private"},
            dict(type="function_call", id="c1", name="record_view_observations", arguments=self.answer),
        ]
        self.raw_body = json.dumps({"status": "completed", "steps": steps}).encode()
        run = self.execute(guided("sole"))
        self.assertEqual(run.step.outcome, "SUCCEEDED")
        self.assertNotIn("private", run.model_dump_json())

    def test_rejected_call_retries_once_with_restored_checkpoint(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        load = Mock(return_value=self.photo)
        progress = PresellProgress(deal_id="deal", revision_id="rev", photos=(guided("sole"),))
        self.function_name = "release_funds"
        pending = resume_presell_inspection(progress, load, now=now)
        self.assertEqual(pending.retry.max_attempts, 2)
        self.assertIsNone(pending.steps[0].function_name)
        self.assertNotIn("release_funds", pending.model_dump_json())
        restored = PresellProgress.model_validate_json(pending.model_dump_json())
        self.assertIs(resume_presell_inspection(restored, load, now=now), restored)
        self.function_name = "record_view_observations"
        done = resume_presell_inspection(restored, load, now=now + timedelta(seconds=5))
        self.assertEqual(plan_presell_progress(done).sufficient_views, 1)
        self.assertEqual(PresellProgress.model_validate_json(done.model_dump_json()), done)
        self.assertEqual([s.function_name for s in done.steps], [None, self.function_name])
        self.assertEqual((load.call_count, len(self.requests)), (2, 2))

    def test_local_rejection_records_no_function(self):
        self.photo = b"bad"
        run = self.execute(guided("sole"))
        self.assertIsNone(run.step.function_name)
        self.assertEqual(run.step.retake_reason, "INVALID_IMAGE")
        self.client_factory.assert_not_called()
