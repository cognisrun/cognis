# Setup, Doctor and system notices

Setup takes a person from a running instance to a working assistant. It can be
run again at any time and never replaces what exists. User documentation:
[Getting Started](../guide/getting-started.md).

## Owners

| Concern | Owner |
|---|---|
| Setup state, main assistant, first chat | `core/setup.py` |
| Starters (apps and optional integrations by package ID) | `core/setup_starters.py` |
| Doctor checks and report | `core/doctor.py` |
| Agent access | `core/setup_tool.py` (`cognis_setup`, schema in `tools/builtin/workflow.py`) |
| System notices and Fix it | `core/inbox.py`, `core/failure_fixes.py` |
| First-chat procedure | `instance-setup` skill (`system_skills/instance_setup.md`) |

## State

`ui.onboarding` in the person's UI state holds `status`, `run_id`,
`current_step`, the chosen main assistant, starters (null until chosen), time
zone, language and the first chat's conversation. It records choices only;
providers, executors, agents and apps are read from their owners. Everyone gets
all five steps (`models`, `executor`, `assistant`, `starters`, `chat`): a person
can bring their own subscription and computer to an instance that offers neither.

`PUT /api/v1/setup` takes one action: `start`, `step`, `update` (choices without
moving), `complete` or `dismiss`. An unknown starter is refused.

## First chat

`POST /api/v1/setup/chat` sends one message with the choices to the main
assistant's main chat and completes the run. The turn's idempotency key is the
run ID, so a repeat returns the same chat and sends nothing again. The message
is an ordinary user turn: approvals and guardrails apply unchanged.

## Management access

Agent templates never grant instance management. Setup's "Let my assistant
manage Cognis" is set by the person through the agent update API. `cognis_setup`
cannot change it. The tool belongs to the person's own primary agent; its
changes are refused outside the person's own root chat and for viewers.

## Doctor

Per run: one generation call per configured model grade (`cognis/<grade>`,
resolved for the person, no retries), the executor self-test, each own app
setup's health, and Intaris and installed Mnemory. Grades without a target are
`skipped` with `not_configured`. An own executor that never connected is `skipped`
with `never_connected` and can be removed there. When an own agent uses the Rules
profile, one probe session checks that Intaris accepts it: `guardrails_needs_update`
only when Intaris refuses the profile itself, `guardrails_settings_refused` when it
takes the profile but acknowledges settings Cognis refuses (that agent's sessions
would fail too), `skipped` for anything else; Doctor never changes the agent. Reports keep fixed codes and the model name,
never provider error text. Grade calls can be billed, so Doctor runs only when a
person or their agent asks.

## Main assistant

The chosen agent, else the person's default routing agent, limited to their own
active primary agents. It leads the dock and receives Fix it requests.
