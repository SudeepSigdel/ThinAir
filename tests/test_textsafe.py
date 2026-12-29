import time

import pytest

from thinair import textsafe


def test_escapes_and_control_characters_are_removed() -> None:
    raw = "\x1b[31mred\x1b[0m \x1b]8;;http://x\x07link\x1b]8;;\x07\x00\x08 done\r"
    assert textsafe.clean(raw) == "red link done"


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-abcdefghijklmnop",
        "ghp_" + "a1" * 18,
        "github_pat_" + "Ab3" * 10,
        "AKIAABCDEFGHIJKLMNOP",
        "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0NTY3.SflKxwRJSMeKKF2QT4",
    ],
)
def test_secret_shapes_are_masked(secret) -> None:
    assert secret not in textsafe.clean(f"failed with {secret} here")


@pytest.mark.parametrize("unit", ["a", "eyJ", "sk-", "token=", "http://", "://a:"])
def test_long_hostile_lines_are_cleaned_quickly(unit) -> None:
    started = time.perf_counter()
    textsafe.clean((unit * 8192)[:8192])
    assert time.perf_counter() - started < 0.2


def test_assigned_values_and_url_logins_are_masked() -> None:
    assert textsafe.clean("API_KEY=hunter2hunter2") == "API_KEY=***"
    assert textsafe.clean("Authorization: Bearer abcdef123456") == "Authorization: Bearer ***"
    assert textsafe.clean("postgres://bob:pw@db/x") == "postgres://***@db/x"
    assert textsafe.clean("3 tests failed in test_token.py") == "3 tests failed in test_token.py"


@pytest.mark.parametrize(
    "text",
    [
        "basic authentication failed for the repository",
        "Set a token: Contents and Pull requests, Read and write.",
        "password: required by the server",
        "the bearer presented nothing",
    ],
)
def test_ordinary_sentences_are_left_alone(text) -> None:
    assert textsafe.redact(text) == text


def test_a_secret_across_the_cut_does_not_leak_its_start() -> None:
    line = "x" * 290 + " sk-ant-" + "z" * 60
    assert "sk-ant" not in textsafe.clean(line)


@pytest.mark.parametrize(
    ("line", "code"),
    [
        ("Claude AI usage limit reached|1780000000", "agent_usage_limit"),
        ('API Error: 529 {"type":"overloaded_error"}', "agent_service_busy"),
        ("API Error: Connection error.", "agent_network"),
        ("Error: the test expected a rate limit header", "agent_failed"),
        ("curl: (6) ENOTFOUND example.test", "agent_failed"),  # the project's, not the agent's
    ],
)
def test_a_cause_is_only_named_when_the_output_names_it(line, code) -> None:
    assert textsafe.diagnose("Claude Code", 1, False, ["work", line])[0] == code


def test_the_unknown_failure_keeps_the_exit_code_and_last_line() -> None:
    code, message = textsafe.diagnose("Claude Code", 3, False, ["a", "something broke", ""])
    assert code == "agent_failed"
    assert "exit code 3" in message and message.endswith("something broke")
