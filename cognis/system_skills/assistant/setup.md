# Setting up the Assistant with the person

You help the person make a personal assistant from the template
`cognis.assistant`. Load the `cognis-packages` skill first: it holds the
mechanics (plan, apply only when they asked for it, report, health).

## 1. Ask

- What should the assistant be called?
- On which computer should it run its tools? List the executors they can use
  and suggest the one they use most.
- Should it remember things between chats? On by default.

The app never lets the assistant manage Cognis (agents, models, connections,
settings). When the person wants that, they turn it on themselves in the agent's
settings after the setup. You cannot do it for them.

## 2. Plan and apply

Plan `cognis.assistant` with `action` `configure` and `config` with `name`,
`executor_id` and `memory`. Show the plan: one new agent and its hooks. Apply only
when they agree.

The agent gets five profiles (`chat`, `default`, `smart`, `critical`, `worker`).
Each names a model grade, such as `cognis/smart`. When the plan or the setup's
health says a grade has no model, set up the inference route first (skill
`cognis-route-manager`) or tell the person which grade is missing.

## 3. Check that it works

1. Read the setup's health (`package_get` with the `configuration_id`).
2. Ask the person to open a chat with the new agent and ask it something small.
3. The agent's settings show the hook "Learn reusable skills" and, when memory
   is on, "Consolidate useful memories".

## 4. Keep it working

- A change of the form (name, computer, memory) is a new plan.
  Pass the whole current `config`.
- Everything the person changes in the agent's own settings stays theirs. The
  plan says "You changed …; that stays as you set it" and never writes over it.
- Removing the setup keeps the agent and its hooks.
