from unittest.mock import Mock

import pytest

from app.llms.cloudflare_fallback import CloudflareFallback
from app.llms.types import LLMGeneration, LLMProviderInfo, LLMProviderRateLimitError
from app.services.agent_harness_service import (
    AgentBudgetExceeded, AgentBudgetUnavailable, _GenerationAllowance,
    _BudgetedGenerationProvider, _guard_generation_provider,
)


def provider(*, cap=200, output=50, input_tokens=100):
    result = Mock()
    result.info = LLMProviderInfo("test", "test", cap)
    result.generate.return_value = LLMGeneration(
        "synthetic answer", "test", "test",
        input_tokens=input_tokens, output_tokens=output,
    )
    return result


def call(guard):
    return guard.generate(instructions="Use evidence", input_text="Fictional evidence")


def test_preflight_blocks_network_call_when_input_allowance_exhausted():
    upstream = provider()
    guard = _BudgetedGenerationProvider(upstream, _GenerationAllowance(500, 1000))
    with pytest.raises(AgentBudgetExceeded):
        call(guard)
    upstream.generate.assert_not_called()


def test_unknown_usage_does_not_release_reservation():
    upstream = provider(output=None, input_tokens=None)
    allowance = _GenerationAllowance(1000, 300)
    guard = _BudgetedGenerationProvider(upstream, allowance)
    call(guard)
    assert allowance.input_used > 512 and allowance.output_used == 200
    with pytest.raises(AgentBudgetExceeded):
        call(guard)
    assert upstream.generate.call_count == 1


def test_reported_usage_reconciles_and_later_calls_are_bounded():
    upstream = provider()
    allowance = _GenerationAllowance(2000, 250)
    guard = _BudgetedGenerationProvider(upstream, allowance)
    call(guard)
    call(guard)
    assert (allowance.input_used, allowance.output_used) == (200, 100)
    with pytest.raises(AgentBudgetExceeded):
        call(guard)
    assert upstream.generate.call_count == 2


def test_primary_429_consumes_conservative_reservation_and_blocks_overspend():
    primary, alternate = provider(), provider()
    primary.generate.side_effect = LLMProviderRateLimitError("synthetic")
    wrapper = CloudflareFallback(primary, alternate)
    guarded = _guard_generation_provider(wrapper, _GenerationAllowance(2000, 300))
    with pytest.raises(AgentBudgetExceeded):
        call(guarded)
    primary.generate.assert_called_once()
    alternate.generate.assert_not_called()


def test_primary_and_fallback_share_one_allowance():
    primary, alternate = provider(), provider()
    primary.generate.side_effect = LLMProviderRateLimitError("synthetic")
    allowance = _GenerationAllowance(2000, 450)
    guarded = _guard_generation_provider(CloudflareFallback(primary, alternate), allowance)
    call(guarded)
    assert allowance.output_used == 250
    call(guarded)
    assert allowance.output_used == 300
    with pytest.raises(AgentBudgetExceeded):
        call(guarded)
    assert alternate.generate.call_count == 2


def test_guard_does_not_expose_unmetered_stream():
    upstream = provider()
    guard = _BudgetedGenerationProvider(upstream, _GenerationAllowance(2000, 300))
    with pytest.raises(AgentBudgetUnavailable):
        guard.stream(instructions="Synthetic", input_text="Evidence")
    upstream.stream.assert_not_called()


def test_fallback_rechecks_authority_after_primary_rate_limit():
    primary, alternate = provider(), provider()
    primary.generate.side_effect = LLMProviderRateLimitError("synthetic")
    check = Mock(side_effect=[None, AgentBudgetUnavailable("revoked")])
    allowance = _GenerationAllowance(2000, 450, check_authority=check)
    guarded = _guard_generation_provider(CloudflareFallback(primary, alternate), allowance)
    with pytest.raises(AgentBudgetUnavailable, match="revoked"):
        call(guarded)
    primary.generate.assert_called_once()
    alternate.generate.assert_not_called()
    assert check.call_count == 2
    assert allowance.output_used == 200
