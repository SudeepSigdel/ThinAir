# Changelog

## 0.5.0 - 2026-12-29

### Added
- **Check in a clean copy**: tests the change again from a fresh clone of the starting commit;
  automatic when the agent touched tests, test settings or installed packages.
- One command to try it on Windows (`install.ps1`), and a cloud-init file for a new server.
- The installer warns about low disk or memory, explains a busy port, and ends with a one-time
  sign-in link when there is no phone address.
- Start a task from the home screen.
- Progress steps with the time each one took, and where a failed task stopped.
- Thinair runs the project's tests on the agent's change and shows the outcome with the result.
- Model and effort choice, and replies that continue a finished task.
- What each run used, and a Usage screen by model and project.
- Commit and pull request text written by the agent, editable before anything is pushed.
- Choose the branch name for a pull request. Thinair never overwrites commits it did not push.
- Developer tools (git, compilers, curl) in the agent's container.

- A labelled sample result you can look at with no account.
- A warning when the agent changed the tests or the installed packages.

### Changed
- A finished task says "Finished", not "Done": whether it works is the test result's job.
- OpenCode asks you to agree before its first task, because free models may train on what is sent.
- New look: one calm stylesheet, a new icon, fewer prompts on screen.
- A sign-in that is missing is reported before a task starts, and what you typed is kept.
- The log-in screen leads with the short code.
- Newer agents: Claude Code 2.1.358, Codex 0.180.0, Gemini CLI 0.74.1.

### Fixed
- A sign-in link now waits for you to press **Sign in**, and warns over plain `http://`.
- A pytest run that ended early with no summary is no longer shown as passed.
- Re-running the installer with another port ignored it and reported success.
- Failures name a cause when the agent's output does, with keys and tokens masked.
- Every job step waited 5 s after its container had finished, about a minute per job.
- The agent saw Thinair's internal snapshot as the project's newest commit.
- "Try a first task" had no task box when no agent had been chosen.
- Raw `thinking_tokens` lines in the live log.
