"""What one agent run used, in one shape whatever the CLI reports.

Sources: Claude Code's `result` message (`usage`, `modelUsage`, `total_cost_usd`; the SDK
cost-tracking docs: `modelUsage` includes subagents, `usage` does not), Codex `turn.completed`
usage, Gemini `result.stats`. Costs are the CLI's own estimate, never computed here."""

from typing import Any


def _int(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0


def run_usage(data: dict[str, Any]) -> dict[str, Any]:
    """`{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, models, turns}`;
    only the parts the agent reported (empty dict = it reported nothing)."""
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }
    models: list[str] = []
    per_model = data.get("modelUsage")
    if isinstance(per_model, dict) and per_model:
        for name, u in per_model.items():
            if not isinstance(u, dict):
                continue
            models.append(str(name)[:80])
            totals["input_tokens"] += _int(u.get("inputTokens"))
            totals["output_tokens"] += _int(u.get("outputTokens"))
            totals["cache_read_tokens"] += _int(u.get("cacheReadInputTokens"))
            totals["cache_write_tokens"] += _int(u.get("cacheCreationInputTokens"))
    else:
        u = data.get("usage") or data.get("stats")
        if isinstance(u, dict):
            totals["input_tokens"] = _int(u.get("input_tokens"))
            totals["output_tokens"] = _int(u.get("output_tokens"))
            totals["cache_read_tokens"] = _int(
                u.get("cache_read_input_tokens") or u.get("cached_input_tokens") or u.get("cached")
            )
            totals["cache_write_tokens"] = _int(u.get("cache_creation_input_tokens"))
    out: dict[str, Any] = {k: v for k, v in totals.items() if v}
    if models:
        out["models"] = models[:10]
    if turns := _int(data.get("num_turns")):
        out["turns"] = turns
    return out
