"""Unit tests for input guardrail behavior and failure handling."""

from unittest.mock import MagicMock

from guardrails.input_guardrail import evaluate_input_guardrail, input_guardrail_node
from models.travel import GuardrailDecision


def test_guardrail_allows_valid_travel_request():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = GuardrailDecision(
        allowed=True, reason="Valid travel planning request.", category="travel"
    )

    decision, calls = evaluate_input_guardrail("Plan a 5 day trip to Japan", mock_llm)
    assert decision.allowed is True
    assert decision.category == "travel"
    assert calls == 1


def test_guardrail_blocks_unrelated_request():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.return_value = GuardrailDecision(
        allowed=False, reason="Not travel related.", category="unrelated"
    )

    result = input_guardrail_node({"user_query": "Write a Python binary search"}, mock_llm)
    assert result["guardrail_allowed"] is False
    assert result["guardrail_error"] is False
    assert "Not travel related." in result["final_response"]


def test_guardrail_blocks_empty_input_without_llm_call():
    mock_llm = MagicMock()
    decision, calls = evaluate_input_guardrail("   ", mock_llm)
    assert decision.allowed is False
    assert decision.category == "invalid_input"
    assert calls == 0
    mock_llm.with_structured_output.assert_not_called()


def test_guardrail_fails_closed_on_malformed_llm_response():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.side_effect = ValueError("Structured output failed")
    mock_llm.invoke.return_value = MagicMock(content="not valid json at all")

    decision, calls = evaluate_input_guardrail("Plan a trip to Rome", mock_llm)
    assert decision.allowed is False
    assert decision.category == "error"
    assert calls == 1


def test_guardrail_fails_closed_on_llm_exception():
    mock_llm = MagicMock()
    mock_llm.with_structured_output.side_effect = RuntimeError("API down")
    mock_llm.invoke.side_effect = RuntimeError("API down")

    result = input_guardrail_node({"user_query": "Plan a trip to Rome"}, mock_llm)
    assert result["guardrail_allowed"] is False
    assert result["guardrail_error"] is True
    assert result["agent_execution_status"]["input_guardrail"] == "failed"
