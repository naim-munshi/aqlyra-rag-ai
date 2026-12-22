"""Offline release check for text Converse routing, never a model quality score."""
from types import SimpleNamespace
from unittest.mock import patch

from app.llms import registry
from app.services import quality_model_routing as routing


def check_profiles(messages: list[str]) -> int:
    # Include explicit quality triggers even when the frozen blind set has none.
    probes = [*messages, "Compare A and B", "設計を比較して", "ক ও খ তুলনা করো"]
    checked = 0
    for enabled in (False, True):
        config = SimpleNamespace(
            LLM_PROVIDER="groq", LLM_MODEL="openai/gpt-oss-20b",
            LLM_QUALITY_ROUTING_ENABLED=enabled, LLM_QUALITY_MODEL="openai/gpt-oss-120b",
            LLM_QUALITY_MAX_OUTPUT_TOKENS=1600, LLM_MAX_OUTPUT_TOKENS=800,
            LLM_REASONING_EFFORT="low", LLM_TIMEOUT_SECONDS=14, LLM_MAX_RETRIES=0,
            GROQ_API_KEY="synthetic-account", GUEST_GROQ_MODEL="unused-fallback",
        )
        with (
            patch.object(registry, "settings", config),
            patch.object(routing, "settings", config),
            patch.object(registry, "create_llm_provider", side_effect=dict),
            patch.object(routing, "create_llm_provider", side_effect=dict),
        ):
            for index, message in enumerate(probes):
                guest = routing.guest_converse_profile(message, config)
                account = routing.select_provider_for_normal_chat(message=message)
                if (
                    account["provider_name"] != "groq"
                    or account["model_name"] != guest.model
                    or account["max_output_tokens"] != guest.max_output_tokens
                    or account["reasoning_effort"] != guest.reasoning_effort
                    or account["api_key"] != config.GROQ_API_KEY
                ):
                    raise ValueError(f"Converse profile mismatch at {index}, quality={enabled}")
                if index >= len(messages):
                    expected = config.LLM_QUALITY_MODEL if enabled else config.LLM_MODEL
                    if guest.model != expected:
                        raise ValueError(f"Incorrect quality routing at {index}, quality={enabled}")
                checked += 1
    return checked
