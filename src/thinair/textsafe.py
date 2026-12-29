"""Program output is untrusted: strip terminal escapes and mask anything shaped like a secret
before it is stored or shown. Also: say why an agent run failed, when the output says so."""

import re

MAX_LINE = 300
_ESCAPES = re.compile(r"\x1b(\][^\x07\x1b]*(\x07|\x1b\\)?|\[[0-?]*[ -/]*[@-~]|[@-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SECRETS = [
    re.compile(p, re.I)
    for p in (
        r"sk-[A-Za-z0-9_-]{8,}",
        r"gh[pousr]_[A-Za-z0-9_.-]{16,}",
        r"github_pat_[A-Za-z0-9_]{16,}",
        r"AIza[A-Za-z0-9_-]{20,}",
        r"AKIA[A-Z0-9]{16}",
        r"\beyJ[A-Za-z0-9_-]{10,2000}\.[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]+",
        r"thinair_[A-Za-z0-9_-]{20,}",
    )
]
# The value after "Authorization: Bearer", "API_KEY=", "password:" and the like. It has to look
# like a secret (a digit, or long), or ordinary sentences such as "a token: Contents" get mangled.
_ASSIGNED = re.compile(
    r"((?:authorization:\s*(?:bearer|basic)|\bbearer)\s+|"
    r"(?:token|secret|password|passwd|api[_-]?key)[\"']?\s*[=:]\s*[\"']?)"
    r"(?=[^\s\"',;]{0,200}\d|[^\s\"',;]{20})[^\s\"',;]{6,}",
    re.I,
)
_URL_LOGIN = re.compile(r"(://)[^/\s:@]{1,256}:[^/\s@]{1,1024}@")


def redact(text: str) -> str:
    text = _URL_LOGIN.sub(r"\1***@", text)
    for pattern in _SECRETS:
        text = pattern.sub("***", text)
    return _ASSIGNED.sub(r"\1***", text)


def clean(line: str, limit: int = MAX_LINE) -> str:
    """One line, safe to show. Redacts before cutting, so no half of a secret survives."""
    return redact(_CONTROL.sub("", _ESCAPES.sub("", line)))[:limit]


# Only messages that name their own cause; anything else stays "reported a failure".
_CAUSES = [
    (
        "agent_usage_limit",
        r"usage limit|rate[ _-]?limit(ed| exceeded| reached|_error)|\b429 |quota exceeded|"
        r"credit balance is too low",
        "Your agent account has hit its usage limit. Wait for it to reset, then run again.",
    ),
    (
        "agent_service_busy",
        r"overloaded_error|API Error: (529|503)",
        "The agent's service is overloaded. Run again in a few minutes.",
    ),
    (
        "agent_network",
        r"API Error: .*(ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN|fetch failed)|"
        r"API Error: Connection error|stream disconnected before completion",
        "The agent couldn't reach its service. Check the server's internet connection, "
        "then run again.",
    ),
]


def diagnose(name: str, exit_code: int | None, oom: bool, output: list[str]) -> tuple[str, str]:
    """(error code, message) for a failed agent run, from how it ended and its last lines."""
    lines = [c for c in (clean(ln).strip() for ln in output[-12:]) if c]
    last = f" Last output: {lines[-1]}" if lines else ""
    for code, pattern, message in _CAUSES:
        if any(re.search(pattern, ln, re.I) for ln in lines):
            return code, message + last
    if oom:
        return "agent_memory", f"{name} ran out of memory.{last}"
    said = f" (exit code {exit_code})" if exit_code else ""
    return "agent_failed", f"{name} reported a failure{said}.{last}"
