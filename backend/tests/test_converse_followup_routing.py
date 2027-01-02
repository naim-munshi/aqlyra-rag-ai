"""Offline Converse routing checks with no credentials, models or network."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.services import quality_model_routing as routing


class FollowupTests(TestCase):
    def test_guest_and_account_retain_complexity_for_explicit_followups(self):
        config = SimpleNamespace(
            LLM_PROVIDER="groq", LLM_MODEL="base", LLM_QUALITY_ROUTING_ENABLED=True,
            LLM_QUALITY_MODEL="openai/gpt-oss-120b", LLM_QUALITY_MAX_OUTPUT_TOKENS=1600,
            GROQ_API_KEY="synthetic", LLM_TIMEOUT_SECONDS=14, LLM_MAX_OUTPUT_TOKENS=800,
            LLM_REASONING_EFFORT="low",
        )
        history = [SimpleNamespace(role="user", content="Compare cache designs"),
                   SimpleNamespace(role="assistant", content="Synthetic answer")]
        with (patch.object(routing, "settings", config),
              patch.object(routing, "create_llm_provider", side_effect=dict) as factory,
              patch.object(routing, "create_configured_llm_provider", return_value="base")):
            for question in ("Are you sure?", "aro deeply koro", "আবার যাচাই করো।", "もう一度確認して。",
                             "abr check kro", "আবার চেক করো", "再度確認してください"):
                guest = routing.guest_converse_profile(question, config, history=history)
                signed = routing.select_provider_for_normal_chat(message=question, history=history)
                self.assertEqual(guest.model, config.LLM_QUALITY_MODEL)
                self.assertEqual(signed["model_name"], guest.model)
                self.assertEqual(signed["reasoning_effort"], guest.reasoning_effort)
                self.assertNotIn("history", signed)
                self.assertNotIn("Compare cache designs", repr(signed))
            self.assertEqual(factory.call_count, 7)
            for question in ("thanks", "short a bolo", "Translate this", "are you sure about lunch?"):
                self.assertEqual(routing.guest_converse_profile(question, config, history=history).model, "base")
            config.LLM_QUALITY_ROUTING_ENABLED = False
            self.assertEqual(routing.guest_converse_profile("Are you sure?", config, history=history).model, "base")
            self.assertEqual(routing.select_provider_for_normal_chat(message="Are you sure?", history=history), "base")

    def test_only_last_complete_user_pair_can_supply_complexity(self):
        user = SimpleNamespace(role="user", content="hi")
        assistant = SimpleNamespace(role="assistant", content="debug this architecture")
        old = SimpleNamespace(role="user", content="Compare choices")
        for history in ([], [old], [assistant, old], [old, assistant, user, assistant]):
            self.assertFalse(routing.is_complex_request("are you sure?", history=history))
        self.assertFalse(routing.is_complex_request("x"*12001, history=[old, assistant]))

    def test_multilingual_reasoning_requests(self):
        for text in ("duita approach tulona koro", "eta bishleshon koro",
                     "explain step by step", "ধাপে ধাপে সমাধান করো", "段階的に解説して"):
            self.assertTrue(routing.is_complex_request(text), text)
