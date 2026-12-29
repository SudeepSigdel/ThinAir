import importlib.util
from pathlib import Path

from thinair.agents.config import load_agents, parse_agent

spec = importlib.util.spec_from_file_location(
    "update_agents", Path(__file__).resolve().parent.parent / "scripts" / "update_agents.py"
)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def test_bumps_every_pinned_package_and_the_version_and_never_downgrades() -> None:
    text = (script.BUILTIN / "claude-acp.yaml").read_text(encoding="utf-8")
    newest = {
        "@anthropic-ai/claude-code": "9.0.0",
        "@agentclientprotocol/claude-agent-acp": "8.1.2",
    }
    new, changes = script.update(text, newest.__getitem__)
    cfg = parse_agent(new)
    assert "claude-code@9.0.0" in cfg.install and "claude-agent-acp@8.1.2" in cfg.install
    assert cfg.version == "8.1.2" and len(changes) == 2
    assert script.update(text, lambda _p: "0.0.1") == (text, [])
    assert script.update(text, lambda _p: "99.0.0-beta.1") == (text, [])  # releases only


def test_every_builtin_agent_is_pinned_and_covered() -> None:
    for agent in load_agents()[0].values():
        assert script.PINNED.search(agent.install or ""), agent.id
