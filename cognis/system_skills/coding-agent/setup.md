# Setting up the Coding agent with the person

You help the person make a coding agent from the template `cognis.coding-agent`.
Load the `cognis-packages` skill first: it holds the mechanics (plan, apply only
when they asked for it, report, health).

## 1. Ask

- What should the agent be called?
- On which computer are their repositories? List the executors they can use.
  The agent edits, builds and tests there, so it needs git and the project's
  tools on that computer.
- Should it remember things between chats? On by default.

## 2. Plan and apply

Plan `cognis.coding-agent` with `action` `configure` and `config` with `name`,
`executor_id` and `memory`. Show the plan and apply only when they agree.

The agent gets six profiles (`worker`, `developer`, `senior`, `deep`,
`architect`, `critical`), each on a model grade such as `cognis/standard`. When
the plan or the setup's health says a grade has no model, set up the inference
route first (skill `cognis-route-manager`) or tell the person which grade is
missing.

Its setting "Can be directed by" is "Main assistant": the person's main
assistant may hand it work in a managed conversation. Other agents may not.

## 3. Check that it works

1. Read the setup's health (`package_get` with the `configuration_id`).
2. Ask the person to open a chat with the agent and ask it to describe one of
   their repositories. It should read the repository's instructions first.

## 4. Keep it working

- A change of the form is a new plan. Pass the whole current `config`.
- Everything the person changes in the agent's own settings stays theirs; the
  plan says so and never writes over it.
- Removing the setup keeps the agent and its hooks.
