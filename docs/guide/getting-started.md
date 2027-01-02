# Getting Started

The shortest path is **deploy → account → Setup**. Setup ends in a chat with your
assistant, which connects your calendar and other services, installs your apps and
shows you the first result. With one Claude or ChatGPT subscription you do not
have to touch model routes, memory or safety settings.

## 1. Deploy the components

Use [Deployment](deployment.md) for production or [Local Compose](local-compose.md)
for Cognis, Intaris and an executor; [Mnemory](memory.md) is optional. The
controller includes the UI but cannot execute host tools.

The [install script](install-script.md) does this on one Linux or macOS machine,
natively or with Docker:

```bash
curl -fsSL https://cognis.run/install.sh | sh
```

To do it by hand, start a fresh local installation with Git and Docker
Compose. Compose pulls the release in `COGNIS_IMAGE_TAG` from `.env.local`.

```bash
git clone https://github.com/cognisrun/cognis.git && cd cognis
cp .env.local.example .env.local
docker compose --env-file .env.local -f compose.local.yml -f compose.published.yml up -d --no-build --pull always --wait cognis mnemory intaris qdrant
docker compose --env-file .env.local -f compose.local.yml logs cognis
```

Open the one-time setup URL from the logs and create the first admin account.
To build from source instead (requires BuildKit), replace the `up` command with
`docker compose --env-file .env.local -f compose.local.yml up -d --build --wait cognis mnemory intaris qdrant`.

Leave both `COGNIS_LOCAL_ADMIN_EMAIL` and `COGNIS_LOCAL_ADMIN_PASSWORD` blank.
Do not run the `seed` service for this path. That separate development/demo
shortcut requires a populated provider API key and pre-creates the account,
provider, agent, executor record, and conversation.

## 2. Run Setup

Setup opens after you create the account. Later you find it under **Settings →
Setup → Run setup again**; `/setup` opens it too. The dashboard offers it until
you finish or close it. Progress is kept on the server, so you can continue on
another device, and running it again keeps everything you already have.

Everyone can run Setup. An administrator connects models for the instance;
another person uses those, or adds their own subscription that only their agents
use. An instance without any shared model provider works.

### Models: "What do you have?"

Choose a Claude subscription, a ChatGPT subscription, an OpenRouter key, Ollama,
or **Advanced** for any other provider. Choose the plan, and Cognis fills the four
[model grades](configuring-providers.md) (`cognis/fast`, `standard`, `smart`,
`frontier`) and checks each with one real call. The calls count against your
subscription or are charged by your provider.

A Claude subscription runs through Claude Code on an executor. If you have none
yet, Setup takes you to the next step first and brings you back.

Pictures, voice and semantic search need their own provider; add one later under
**Settings → Providers**.

### Executor: where your assistant works

Choose a **Kubernetes pod** or a **Docker container** (recommended: isolated from
your own files), or a **Mac**. Setup makes the connection code and the commands;
paste the code when asked. The step then runs a self-test: a command runs on the
executor, and its browser is reported as installed or not. "Installed" does not
prove it opens pages; the first browser tool call does.

See [Executors](executors.md) and [macOS Executor](macos-executor.md).

### Your assistant

Name it, set your time zone and language, and choose the **Assistant** or
**Coding agent** template ([agent templates](creating-agents.md)). If you already
have an assistant you can keep it.

**Let my assistant manage Cognis** is off. Turned on, the assistant can change
agents, models, connections and settings for you, within what your account may
do. Only you can turn it on; templates never grant it.

### What to start with

Pick starters. **Daily brief** (My Day) and **Journal and tasks** (Journal) are
selected. **Coding** adds the Work board, **Research** needs nothing installed.
Connections such as a calendar are optional.

### First chat

**Start chat** opens your assistant's main chat and sends your choices to it. It
uses the `instance-setup` skill: it connects what you want, installs the apps,
shows a first result and explains daily use. Approvals and safety checks apply as
in any chat.

## After setup

- **Main assistant** (Settings → Setup) is the agent that leads the dock and gets
  every "Ask … to fix it" request.
- **Doctor** (same place) checks models, executors, services and apps with real
  calls. A failed check also appears in Notifications with a button that asks
  your assistant to fix it.

## Troubleshooting

- Companions unreachable: check URLs, JWT/public key, releases, and service logs.
- Missing models: refresh discovery and verify exact IDs, account access, and credits.
- Executor unavailable: check logs, token, TLS, runtime state, and applied config.
- Expired account setup URL: restart Cognis or use local `cognis-controller admin create-user`.
