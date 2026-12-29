# Architecture

Cognis is the controller and orchestration layer for self-hosted AI agents. It works with Mnemory for persistent memory, Intaris for guardrails and session content, and executors for tool execution.

![Cognis cloud-native Agent OS](../assets/images/cognis-cloud-native-agent-os.svg)

![Cognis ecosystem overview](../assets/images/cognis-ecosystem-overview.svg)

## The ecosystem at a glance

- **Cognis** owns users, agents, settings, conversations, and orchestration.
- **Mnemory** owns long-term memory, recall sessions, and durable artifacts.
- **Intaris** owns guardrails decisions, session recording, and behavioral analysis.
- **Executors** run tools and can optionally proxy local model inference.

This split keeps Cognis focused on coordination instead of embedding memory, safety, and tool runtimes in one process.

## Cloud-native Agent OS

Cognis is built so the controller can run as stable infrastructure while executors come and go. A stateless cloud executor can handle ephemeral shell, search, LSP, MCP, or browser work. A stateful executor can keep browser profiles, local workspaces, caches, and private-network identity on a persistent host.

This gives you a deployment shape that matches the work:

- put the controller where the UI, routing, and orchestration should live
- put executors near private files, internal networks, browser identities, or local model access
- scale disposable executors for short-lived tasks
- use persistent executor homes only when runtime state should survive

The controller can run as one process or as an HA StatefulSet. HA replicas run
the same image and coordinate through PostgreSQL-backed ownership. One public
Service/Ingress fronts the API replicas, while an internal headless Service
supplies per-pod DNS for authenticated controller forwarding. Optional worker
replicas (`COGNIS_PROCESS_ROLE=worker`) take over the lease-owned background
loops, such as media jobs, the knowledge base indexer and storage maintenance,
so API replicas (`COGNIS_PROCESS_ROLE=api`) spend their CPU on requests. See
[High availability](high-availability.md).

## Controller versus executor

![Controller and executor split](../assets/images/cognis-controller-executor-split.svg)

The most important architecture rule in Cognis is simple:

**the controller decides, the executor does**

That means:

- the controller runs agent loops and workflow logic
- the controller assembles context and calls Mnemory and Intaris
- the executor performs actual tool execution
- the executor never owns memory, sessions, or guardrails policy

Even when Cognis uses an in-process executor for local development, tool calls still go through the executor boundary conceptually.

## How work runs

Everything an agent does runs as steps. A chat turn is one agent step. A
[workflow](workflows.md) has several: fixed tool calls, programs, conditions and
agent steps. A [schedule](schedules.md) starts a workflow at set times. Its first
fixed steps can find that there is nothing to do, and then the run ends without a
model.

## Apps on top of the platform

![Four layers, from bottom to top: the Cognis platform, used by every app; the app package, the same for everyone; an optional preset with the words of one field; and one person's setup with their sources, agents, criteria, permissions and hours](../assets/images/cognis-app-layers.svg)

An app adds no new kind of server. It is made of parts the controller already
runs: skills, workflows, schedules, a data file and a [Rich
document](rich-at-a-glance.md). A [package](packages.md) puts them together so
that they can be set up, updated and removed as one.

Work board, Journal and My Day come with Cognis. [How Cognis apps
work](how-apps-work.md) explains how the parts fit together, and what is the same
for everyone and what is yours.

## What Cognis stores itself

Cognis stores:

- users and API keys
- agent definitions
- workflow templates, schedules and task metadata
- packages and their setups
- documents and data files, in its artifact storage
- secrets and provider settings
- conversation and session metadata

Cognis does **not** duplicate the durable content owned by Mnemory or Intaris.

## Why this design matters

This architecture makes Cognis easier to reason about and easier to deploy:

- you can move tool execution to a user-local or remote machine
- you can keep memory and guardrails as separate services
- you can scale the controller without turning it into a giant stateful monolith
- you can route inference through executors when model access is local

## Where to learn more next

- [How Cognis apps work](how-apps-work.md): from the platform to your own setup
- [Executors](executors.md): where tools run and how calls reach them
- [Channels](channels.md): adapters on the controller or on an executor
- [Workflows](workflows.md): how tasks and steps run
