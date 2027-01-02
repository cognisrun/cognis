# LongMemEval: notes versus Mnemory

Compares how well agents with the `notes` and `mnemory` memory backends answer
[LongMemEval](https://github.com/xiaowu0162/LongMemEval) questions about earlier
conversations.

**A real run calls paid models.** Run it only with the maintainer's approval for
that run (see "No paid inference" in `AGENTS.md`), and pass the approved run ID as
`--approved-run`. Without it the script only prints the plan.

## Dry run

```bash
uv run python scripts/eval/longmemeval/run.py longmemeval_s.json --limit 20
```

It reads the dataset, checks the fields it uses and prints the number of agents,
conversations, agent turns and judge calls per backend, with a minimum input token
estimate. It opens no network connection.

## Real run

For each question and backend the script creates an agent with that backend and
guardrails off, sends each earlier conversation as one message in its own
conversation, asks the question in a new conversation and grades the answer with
the judge model through `/v1/chat/completions`. Results go to
`<out>/<approved-run>.jsonl`, one line per answer.

```bash
uv run python scripts/eval/longmemeval/run.py longmemeval_s.json --limit 20 \
  --approved-run <id> --base-url https://cognis.example.org \
  --email eval@example.org --password ... \
  --agent-model <model> --judge-model <model> --executor-id <executor> \
  --settle-seconds 120
```

Use a test instance with both backends installed and a user that exists only for
the evaluation. `--settle-seconds` gives notes agents time for their idle memory
pass before the question. The real-run path has not been exercised yet; expect to
adjust it on the first approved run.
