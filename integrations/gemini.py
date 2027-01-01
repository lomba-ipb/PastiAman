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


def request_image_function(
    data: bytes, mime_type: str, instruction: str, schema: dict, functions: dict[str, str],
) -> tuple[str, dict]:
    return _request_function([_image(data, mime_type)], instruction, schema, functions)


def request_image_pair_function(
    *, presell: tuple[bytes, str], postsell: tuple[bytes, str], context: str,
    instruction: str, schema: dict, functions: dict[str, str],
) -> tuple[str, dict]:
    """Keep untrusted observations in the user input, separate from the instructions."""
    content = [{"type": "text", "text": context}, _image(*presell), _image(*postsell)]
    return _request_function(content, instruction, schema, functions)


def _image(data: bytes, mime_type: str) -> dict:
    return {"type": "image", "mime_type": mime_type, "data": b64encode(data).decode("ascii")}


def _request_function(
    content: list[dict], instruction: str, schema: dict, functions: dict[str, str],
) -> tuple[str, dict]:
    """Request a single native call. Django validates arguments and runs the function."""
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
                input=content,
                tools=[
                    {"type": "function", "name": name, "description": description, "parameters": schema}
                    for name, description in functions.items()
                ],
                generation_config={
                    "max_output_tokens": 2048,
                    "tool_choice": {"allowed_tools": {"mode": "any", "tools": list(functions)}},
                },
                store=False,
                automatic_continuation=False,
            )
    except errors.APIError as exc:
        if exc.status_code in (400, 401, 403, 404):
            raise GeminiConfigurationError("Gemini rejected the request") from None
        if isinstance(exc, errors.APIConnectionError) or exc.status_code in (408, 429, 500, 502, 503, 504):
            raise GeminiUnavailable("Gemini temporarily unavailable", _retry_after(exc)) from None
        raise InvalidGeminiResponse("Unexpected Gemini response") from None

    steps = getattr(result, "steps", None)
    if getattr(result, "status", None) not in ("requires_action", "completed") or not isinstance(steps, list):
        raise InvalidGeminiResponse("Missing or incomplete Gemini interaction")
    if getattr(result, "errors", None) or getattr(result, "error", None) is not None:
        raise InvalidGeminiResponse("Gemini reported an interaction error")
    call = None
    for step in steps:
        if getattr(step, "error", None) is not None:
            raise InvalidGeminiResponse("Gemini reported a step error")
        if getattr(step, "type", None) == "thought":
            continue
        if getattr(step, "type", None) != "function_call" or call is not None:
            raise InvalidGeminiResponse("Expected exactly one function call")
        call = step
    call_id = getattr(call, "id", None)
    if not isinstance(call_id, str) or not call_id.strip():
        raise InvalidGeminiResponse("Missing function call ID")
    name = getattr(call, "name", None)
    arguments = getattr(call, "arguments", None)
    if not isinstance(name, str) or name not in functions or not isinstance(arguments, dict):
        raise InvalidGeminiResponse("Invalid or disallowed function call")
    return name, arguments
