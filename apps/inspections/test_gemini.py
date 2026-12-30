import json
from base64 import b64decode
from unittest.mock import patch

import httpx2
from django.test import SimpleTestCase, override_settings
from google.genai import Client
from PIL import Image

from integrations import gemini

from .test_quality import encode, striped_photo
from .tools import inspect_photo_view

SOLE = ("FOREFOOT_TREAD", "MIDFOOT_TREAD", "HEEL_TREAD")
SIDE = ("TOE", "HEEL", "SIDE_PANEL", "MIDSOLE")


def assessments(names, default="VISIBLE", **statuses):
    return [{"region": name, "status": statuses.get(name, default)} for name in names]


@override_settings(GEMINI_API_KEY="test-key", GEMINI_MODEL="test-model", GEMINI_TIMEOUT_SECONDS=7)
class MockGeminiTestCase(SimpleTestCase):
    def setUp(self):
        self.photo = encode(striped_photo())
        self.answer = {
            "item_visible": True, "observed_angle": "sole",
            "regions": assessments(SOLE), "observation": "Sol bawah terlihat jelas.",
            "defects": [],
        }
        self.requests = []
        self.status = "requires_action"
        self.function_name = None
        self.step_error = None
        self.raw_body = None
        self.code = 200

        # Exercise SDK serialization and error handling without a network connection.
        def offline_client(*, api_key, http_options):
            http_options["client_args"] = {"transport": httpx2.MockTransport(self.respond)}
            return Client(api_key=api_key, http_options=http_options)

        self.client_factory = self.enterContext(
            patch.object(gemini.genai, "Client", side_effect=offline_client)
        )

    def respond(self, request):
        self.requests.append(request)
        if self.raw_body is not None:
            return httpx2.Response(200, content=self.raw_body, headers={"content-type": "application/json"})
        if self.code == 0:
            raise httpx2.ReadTimeout("private details", request=request)
        if self.code != 200:
            headers = {"Retry-After": self.retry_after} if hasattr(self, "retry_after") else {}
            return httpx2.Response(self.code, headers=headers, json={"error": {"message": "private details"}})
        name = self.function_name or json.loads(request.content)["tools"][0]["name"]
        output = {"type": "function_call", "id": "call-1", "name": name, "arguments": self.answer}
        if self.step_error:
            output["error"] = self.step_error
        return httpx2.Response(200, json={"status": self.status, "steps": [output]})

    def inspect(self):
        return inspect_photo_view("shoes", "sole", self.photo)


class PhotoViewTests(MockGeminiTestCase):
    def test_matching_view_and_stateless_request(self):
        result = self.inspect()
        self.assertTrue(result.evidence_sufficient)
        self.assertEqual(result.observation, "Sol bawah terlihat jelas.")
        request, = self.requests
        body = json.loads(request.content)
        self.assertFalse(body["store"])
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(request.extensions["timeout"]["read"], 7)
        self.assertIn("sole", body["system_instruction"])
        self.assertIn("observed_angle", body["tools"][0]["parameters"]["required"])
        image = body["input"][0]["content"][0]
        self.assertEqual(image["mime_type"], "image/png")
        self.assertEqual(b64decode(image["data"]), self.photo)

    def test_blur_warning_still_allows_one_jpeg_request(self):
        self.photo = encode(Image.new("RGB", (640, 480)), "JPEG")
        self.assertEqual(self.inspect().retake_reason, "POSSIBLE_BLUR")
        self.assertEqual(len(self.requests), 1)
        image = json.loads(self.requests[0].content)["input"][0]["content"][0]
        self.assertEqual(image["mime_type"], "image/jpeg")

    def test_blur_cutoff_is_strict_and_exposure_alone_is_advisory(self):
        for brightness, sharpness, reason in (
            (128, 7.99, "POSSIBLE_BLUR"),
            (128, 8, None),
            (44, 9, None),
            (221, 9, None),
        ):
            with self.subTest(brightness=brightness, sharpness=sharpness):
                with patch("apps.inspections.quality.measure_photo", return_value=(brightness, sharpness)):
                    result = self.inspect()
                self.assertEqual(result.retake_reason, reason)
                self.assertEqual(result.evidence_sufficient, reason is None)

    def test_wrong_missing_or_unclear_view_requires_retake(self):
        for visible, angle, status, reason in (
            (True, "front", "MISSING", "WRONG_ANGLE"),
            (False, "unknown", "MISSING", "ITEM_NOT_VISIBLE"),
            (True, "unknown", "UNCLEAR", "UNKNOWN_ANGLE"),
            (True, "sole", "UNCLEAR", "UNCLEAR_VIEW"),
        ):
            with self.subTest(visible=visible, angle=angle):
                self.answer.update(
                    item_visible=visible, observed_angle=angle,
                    regions=assessments(SOLE, status), observation="Sol tidak terlihat jelas.",
                )
                result = self.inspect()
                self.assertFalse(result.evidence_sufficient)
                self.assertEqual(result.retake_reason, reason)
                self.assertEqual(result.defects, [])

    def test_rejected_inputs_never_create_a_client(self):
        for args in (("camera", "sole", self.photo), ("shoes", "side", self.photo),
                     ("shoes", "sole", b"bad"), ("shoes", "sole", encode(striped_photo((200, 200))))):
            with self.assertRaises(ValueError):
                inspect_photo_view(*args)
        self.client_factory.assert_not_called()

    def test_invalid_and_contradictory_outputs_are_not_retake_requests(self):
        valid = self.answer
        for answer in (
            "", "not JSON", {}, valid | {"approve": True}, valid | {"item_visible": "true"},
            valid | {"observation": " "}, valid | {"observation": "a" * 501},
            valid | {"observed_angle": "side"}, valid | {"item_visible": False},
            valid | {"item_visible": False, "observed_angle": "unknown"},
            valid | {"evidence_sufficient": True}, valid | {"retake_reason": None},
        ):
            with self.subTest(answer=answer), self.assertRaises(gemini.InvalidGeminiResponse):
                self.answer = answer
                self.inspect()

    def test_incomplete_response_cannot_pass_even_with_valid_json(self):
        self.status = "incomplete"
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()
        self.assertEqual(len(self.requests), 1)

    def test_output_step_error_overrides_valid_json(self):
        self.step_error = {"code": 13, "message": "private details"}
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()

    def test_malformed_interaction_is_a_provider_failure(self):
        for body in (b"null", b"[]"):
            with self.subTest(body=body), self.assertRaises(gemini.InvalidGeminiResponse):
                self.raw_body = body
                self.inspect()

    @override_settings(GEMINI_API_KEY="")
    def test_missing_key_fails_before_request(self):
        with self.assertRaises(gemini.GeminiConfigurationError):
            self.inspect()
        self.client_factory.assert_not_called()

    def test_api_failures_are_sanitized_and_never_retried_automatically(self):
        for code in (0, 429, 503, 401, 403):
            error = gemini.GeminiConfigurationError if code in (401, 403) else gemini.GeminiUnavailable
            with self.subTest(code=code):
                self.code = code
                self.requests.clear()
                with self.assertRaises(error) as caught:
                    self.inspect()
                self.assertNotIn("private details", str(caught.exception))
                self.assertEqual(len(self.requests), 1)
