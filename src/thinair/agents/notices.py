"""Agents that send code somewhere the person may not expect, even with no sign-in of their own.

Each needs one clear yes per person before its first run. Keyed by agent id, not stored in the
agent's YAML, so agents added before the notice existed are covered too."""

# Source and date: docs/agents.md "OpenCode and free models".
DATA_NOTICES = {
    "opencode": (
        "Without your own provider sign-in, OpenCode uses free OpenCode Zen models. Your task and "
        "the code it reads go to OpenCode and the company running the model. Some free models may "
        "use them to improve their models (opencode.ai/docs/zen, read 2026-12-29)."
    ),
}


def choice_name(agent_id: str) -> str:
    return f"ack:{agent_id}"
