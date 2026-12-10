from unittest.mock import Mock

import pytest

from app.llms.request_deadline import research_attempt_deadline, scoped_generation_client
from app.services.agent_harness_service import _GenerationAllowance, _BudgetedGenerationProvider
from app.llms.types import LLMProviderInfo, LLMProviderRequestError


def test_strict_budget_without_deadline_disables_sdk_retries():
    sdk = Mock()
    with research_attempt_deadline(None, disable_retries=True):
        scoped_generation_client(sdk, 7.0)
        sdk.with_options.assert_called_once_with(timeout=7.0, max_retries=0)
    assert scoped_generation_client(sdk, 7.0) is sdk


def test_strict_budget_context_is_reset_after_error():
    sdk = Mock()
    with pytest.raises(RuntimeError), research_attempt_deadline(None, disable_retries=True):
        raise RuntimeError("synthetic")
    assert scoped_generation_client(sdk, 7.0) is sdk


def test_failed_attempt_retains_allowance():
    upstream = Mock()
    upstream.info = LLMProviderInfo("test", "test", 200)
    upstream.generate.side_effect = LLMProviderRequestError("synthetic")
    allowance = _GenerationAllowance(2000, 400)
    guarded = _BudgetedGenerationProvider(upstream, allowance)
    with pytest.raises(LLMProviderRequestError):
        guarded.generate(instructions="Use evidence", input_text="Synthetic")
    assert allowance.input_used > 512
    assert allowance.output_used == 200
