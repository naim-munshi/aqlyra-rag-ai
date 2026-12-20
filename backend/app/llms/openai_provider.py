from collections.abc import Iterator
from math import ceil, isfinite
from typing import Any

from openai import OpenAI

from app.llms.request_deadline import scoped_generation_client
from app.llms.types import (
    LLMGeneration,
    LLMProviderInfo,
    LLMProviderRequestError,
    LLMProviderRateLimitError,
    LLMProviderPayloadTooLargeError,
    LLMStreamEvent,
    LLMProviderResponseError,
    LLMValidationError,
)


def _read_value(
    value: Any,
    name: str,
    default: Any = None,
) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)

    return getattr(
        value,
        name,
        default,
    )


def _response_completed(response: Any) -> bool | None:
    status = _read_value(response, "status")
    if not isinstance(status, str) or not status:
        return None
    return status == "completed"


def _optional_integer(
    value: Any,
) -> int | None:
    if value is None:
        return None

    try:
        return int(value)
    except (
        TypeError,
        ValueError,
    ):
        return None


def _extract_response_text(
    response: Any,
    provider_label: str,
) -> str:
    output_text = _read_value(
        response,
        "output_text",
        "",
    )

    if isinstance(output_text, str):
        cleaned_output = output_text.strip()

        if cleaned_output:
            return cleaned_output

    output_items = _read_value(
        response,
        "output",
        (),
    )

    for item in output_items or ():
        content_parts = _read_value(
            item,
            "content",
            (),
        )

        for part in content_parts or ():
            part_type = _read_value(
                part,
                "type",
                "",
            )

            if part_type == "output_text":
                text = _read_value(
                    part,
                    "text",
                    "",
                )

                if isinstance(text, str):
                    cleaned_text = text.strip()

                    if cleaned_text:
                        return cleaned_text

            if part_type == "refusal":
                refusal = _read_value(
                    part,
                    "refusal",
                    "",
                )

                if isinstance(refusal, str):
                    cleaned_refusal = (
                        refusal.strip()
                    )

                    if cleaned_refusal:
                        return cleaned_refusal

    raise LLMProviderResponseError(
        f"{provider_label} returned "
        "no usable text output"
    )


def _classified_request_error(
    error: Exception, provider_label: str, operation: str
) -> LLMProviderRequestError:
    """Report actionable provider errors; never echo response bodies or secrets."""
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        status_code = getattr(
            getattr(error, "response", None), "status_code", None
        )
    if status_code == 413:
        return LLMProviderPayloadTooLargeError(
            f"{provider_label} request exceeds provider input limit"
        )
    if status_code == 429:
        # Only a bounded numeric Retry-After is propagated, never raw headers.
        retry_after = None
        headers = getattr(getattr(error, "response", None), "headers", {}) or {}
        try:
            seconds = float(headers.get("retry-after", ""))
            if isfinite(seconds) and 0 <= seconds <= 86400:
                retry_after = max(1, ceil(seconds))
        except (TypeError, ValueError, AttributeError):
            pass
        return LLMProviderRateLimitError(
            f"{provider_label} rate limit reached", retry_after_seconds=retry_after,
        )
    return LLMProviderRequestError(
        f"{provider_label} {operation} failed"
    )


class OpenAILLMProvider:
    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gpt-5",
        max_output_tokens: int = 800,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        client: Any | None = None,
        provider_name: str = "openai",
        provider_label: str = "OpenAI",
        api_key_name: str = "OPENAI_API_KEY",
        base_url: str | None = None,
        send_store: bool = True,
        reasoning_effort: str | None = None,
        text_format: dict[str, Any] | None = None,
    ) -> None:
        cleaned_provider_name = (
            provider_name
            .strip()
            .lower()
        )

        cleaned_provider_label = (
            provider_label.strip()
        )

        cleaned_model = model.strip()

        if not cleaned_provider_name:
            raise LLMValidationError(
                "Provider name cannot be empty"
            )

        if not cleaned_provider_label:
            raise LLMValidationError(
                "Provider label cannot be empty"
            )

        if not cleaned_model:
            raise LLMValidationError(
                f"{cleaned_provider_label} "
                "model cannot be empty"
            )

        if max_output_tokens < 1:
            raise LLMValidationError(
                "max_output_tokens must be positive"
            )

        if timeout_seconds <= 0:
            raise LLMValidationError(
                "timeout_seconds must be positive"
            )

        if max_retries < 0:
            raise LLMValidationError(
                "max_retries cannot be negative"
            )

        cleaned_key = api_key.strip()

        if (
            client is None
            and not cleaned_key
        ):
            raise LLMValidationError(
                f"{api_key_name} is required "
                f"for the "
                f"{cleaned_provider_label} "
                "LLM provider"
            )

        self._provider_label = (
            cleaned_provider_label
        )

        self._send_store = send_store

        if text_format is None:
            self._text_format = None
        elif not isinstance(text_format, dict):
            raise LLMValidationError(
                "text_format must be a dictionary"
            )
        else:
            self._text_format = dict(text_format)

        if reasoning_effort is None:
            self._reasoning_effort = None
        else:
            normalized_effort = (
                reasoning_effort.strip().lower()
            )

            if normalized_effort not in {
                "low",
                "medium",
                "high",
            }:
                raise LLMValidationError(
                    "reasoning_effort must be "
                    "low, medium, or high"
                )

            self._reasoning_effort = (
                normalized_effort
            )

        self._info = LLMProviderInfo(
            provider_name=(
                cleaned_provider_name
            ),
            model_name=cleaned_model,
            max_output_tokens=(
                max_output_tokens
            ),
        )

        self._timeout_seconds = timeout_seconds
        if client is not None:
            self._client = client
        else:
            client_options: dict[
                str,
                Any,
            ] = {
                "api_key": cleaned_key,
                "timeout": timeout_seconds,
                "max_retries": max_retries,
            }

            if base_url:
                client_options["base_url"] = (
                    base_url
                )

            self._client = OpenAI(
                **client_options
            )

    @property
    def info(
        self,
    ) -> LLMProviderInfo:
        return self._info

    def stream(
        self,
        *,
        instructions: str,
        input_text: str,
    ) -> Iterator[LLMStreamEvent]:
        cleaned_instructions = (
            instructions.strip()
        )

        cleaned_input = input_text.strip()

        if not cleaned_instructions:
            raise LLMValidationError(
                "LLM instructions cannot be empty"
            )

        if not cleaned_input:
            raise LLMValidationError(
                "LLM input cannot be empty"
            )

        request: dict[str, Any] = {
            "model": self.info.model_name,
            "instructions": (
                cleaned_instructions
            ),
            "input": cleaned_input,
            "max_output_tokens": (
                self.info
                .max_output_tokens
            ),
            "stream": True,
        }

        if self._send_store:
            request["store"] = False

        if self._reasoning_effort is not None:
            request["reasoning"] = {
                "effort": self._reasoning_effort,
            }

        if self._text_format is not None:
            request["text"] = {
                "format": self._text_format,
            }

        try:
            stream = (
                self._client
                .responses
                .create(**request)
            )
        except Exception as exc:
            raise _classified_request_error(
                exc, self._provider_label, "stream creation"
            ) from exc

        final_response: Any = None

        try:
            for event in stream:
                event_type = _read_value(
                    event,
                    "type",
                    "",
                )

                if event_type in {
                    "response.output_text.delta",
                    "response.refusal.delta",
                }:
                    delta = _read_value(
                        event,
                        "delta",
                        "",
                    )

                    if (
                        isinstance(delta, str)
                        and delta
                    ):
                        yield LLMStreamEvent(
                            event_type="delta",
                            delta_text=delta,
                        )

                    continue

                if (
                    event_type
                    == "response.completed"
                ):
                    final_response = (
                        _read_value(
                            event,
                            "response",
                        )
                    )

        except Exception as exc:
            raise _classified_request_error(
                exc, self._provider_label, "response streaming"
            ) from exc

        if final_response is None:
            raise LLMProviderResponseError(
                f"{self._provider_label} "
                "stream ended without "
                "a completed response"
            )

        text = _extract_response_text(
            final_response,
            self._provider_label,
        )

        usage = _read_value(
            final_response,
            "usage",
        )

        response_id_value = _read_value(
            final_response,
            "id",
        )

        response_id = (
            str(response_id_value)
            if response_id_value is not None
            else None
        )

        generation = LLMGeneration(
            text=text,
            is_complete=_response_completed(final_response),
            provider_name=(
                self.info.provider_name
            ),
            model_name=(
                self.info.model_name
            ),
            response_id=response_id,
            input_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "input_tokens",
                    )
                )
            ),
            output_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "output_tokens",
                    )
                )
            ),
            total_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "total_tokens",
                    )
                )
            ),
        )

        yield LLMStreamEvent(
            event_type="complete",
            generation=generation,
        )

    def generate(
        self,
        *,
        instructions: str,
        input_text: str,
    ) -> LLMGeneration:
        cleaned_instructions = (
            instructions.strip()
        )

        cleaned_input = input_text.strip()

        if not cleaned_instructions:
            raise LLMValidationError(
                "LLM instructions cannot be empty"
            )

        if not cleaned_input:
            raise LLMValidationError(
                "LLM input cannot be empty"
            )

        request: dict[str, Any] = {
            "model": self.info.model_name,
            "instructions": (
                cleaned_instructions
            ),
            "input": cleaned_input,
            "max_output_tokens": (
                self.info
                .max_output_tokens
            ),
        }

        if self._send_store:
            request["store"] = False

        if self._reasoning_effort is not None:
            request["reasoning"] = {
                "effort": self._reasoning_effort,
            }

        if self._text_format is not None:
            request["text"] = {
                "format": self._text_format,
            }

        client = scoped_generation_client(self._client, self._timeout_seconds)
        try:
            response = client.responses.create(**request)
        except Exception as exc:
            raise _classified_request_error(
                exc, self._provider_label, "response generation"
            ) from exc

        text = _extract_response_text(
            response,
            self._provider_label,
        )

        usage = _read_value(
            response,
            "usage",
        )

        response_id_value = _read_value(
            response,
            "id",
        )

        response_id = (
            str(response_id_value)
            if response_id_value is not None
            else None
        )

        return LLMGeneration(
            text=text,
            is_complete=_response_completed(response),
            provider_name=(
                self.info.provider_name
            ),
            model_name=(
                self.info.model_name
            ),
            response_id=response_id,
            input_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "input_tokens",
                    )
                )
            ),
            output_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "output_tokens",
                    )
                )
            ),
            total_tokens=(
                _optional_integer(
                    _read_value(
                        usage,
                        "total_tokens",
                    )
                )
            ),
        )