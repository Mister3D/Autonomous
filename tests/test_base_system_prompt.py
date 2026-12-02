"""Pi spawn replaces the coding-assistant preamble."""

from __future__ import annotations

from autonomous.services.pi_rpc import _BASE_SYSTEM_PROMPT


def test_base_system_prompt_is_an_agent_not_a_coding_assistant():
    text = _BASE_SYSTEM_PROMPT.lower()
    assert "coding assistant" not in text
    assert "coding agent harness" not in text
    assert "autonomous" in text
    assert "you are an agent" in text
    assert "companion" not in text
    assert "do the work yourself" in text
    assert "when one method fails" in text
