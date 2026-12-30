"""One stateless Gemini request per inspection attempt."""

from base64 import b64encode
from datetime import UTC, datetime

from django.conf import settings
from django.utils.http import parse_http_date_safe
from google import genai
from google.genai import _interactions as errors


class GeminiError(Exception):
    """A provider failure, never an assessment of the photo."""


class GeminiConfigurationError(GeminiError):
    """Check the server credentials and model configuration."""


class GeminiUnavailable(GeminiError):
    """Transient failure. A later attempt may succeed."""

    def __init__(self, message: str, retry_after: int | datetime | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(error: errors.APIError) -> int | datetime | None:
    response = getattr(error, "response", None)
    if response is None:
        return None
    value = response.headers.get("Retry-After", "").strip()
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return int(value)
    timestamp = parse_http_date_safe(value)
    return datetime.fromtimestamp(timestamp, UTC) if timestamp and timestamp > 0 else None


class InvalidGeminiResponse(GeminiError):
    """No trustworthy result was returned."""


def request_image_json(data: bytes, mime_type: str, instruction: str, schema: dict) -> str:
    key = settings.GEMINI_API_KEY.strip()
    try:
        timeout = int(settings.GEMINI_TIMEOUT_SECONDS)
    except ValueError:
        raise GeminiConfigurationError("Invalid Gemini timeout") from None
    if not key or not settings.GEMINI_MODEL or not 1 <= timeout <= 30:
        raise GeminiConfigurationError("Check Gemini settings")

    options = {"timeout": timeout * 1000, "retry_options": {"attempts": 1}}
    try:
        with genai.Client(api_key=key, http_options=options) as client:
            result = client.interactions.create(
                model=settings.GEMINI_MODEL,
                system_instruction=instruction,
                input=[{"type": "image", "mime_type": mime_type, "data": b64encode(data).decode("ascii")}],
                response_format={"type": "text", "mime_type": "application/json", "schema": schema},
                generation_config={"max_output_tokens": 2048},
                store=False,
                automatic_continuation=False,
            )
    except errors.APIError as exc:
        if exc.status_code in (400, 401, 403, 404):
            raise GeminiConfigurationError("Gemini rejected the request") from None
        if isinstance(exc, errors.APIConnectionError) or exc.status_code in (408, 429, 500, 502, 503, 504):
            raise GeminiUnavailable("Gemini temporarily unavailable", _retry_after(exc)) from None
        raise InvalidGeminiResponse("Unexpected Gemini response") from None

    if getattr(result, "status", None) != "completed" or not result.output_text:
        raise InvalidGeminiResponse("Missing or incomplete Gemini output")
    if any(getattr(step, "error", None) for step in result.steps):
        raise InvalidGeminiResponse("Gemini reported a step error")
    return result.output_text
