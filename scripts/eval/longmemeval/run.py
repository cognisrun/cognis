"""LongMemEval comparison of Cognis memory backends.

Dry run (the default) reads a LongMemEval dataset file and prints what a real run
would send: agents, conversations, model turns and judge calls, with a rough token
estimate. It opens no network connection.

A real run drives a Cognis instance through its public API and calls paid models.
It needs the maintainer's approval for that run, passed as ``--approved-run``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BACKENDS = ("notes", "mnemory")
CHARS_PER_TOKEN = 4

JUDGE_PROMPT = """You grade an answer to a question about earlier conversations.
Question: {question}
Correct answer: {answer}
Answer to grade: {response}
Reply with one word: yes if the answer to grade contains the correct answer or is
equivalent to it, otherwise no. For abstention questions, yes means the answer says
the information is not available."""


@dataclass(frozen=True)
class Question:
    """One LongMemEval item, reduced to what the harness sends."""

    question_id: str
    question_type: str
    question: str
    answer: str
    question_date: str
    sessions: list[tuple[str, list[dict[str, str]]]]


@dataclass
class Plan:
    """What a run sends per backend, summed over all questions."""

    questions: int = 0
    backends: tuple[str, ...] = ()
    agents: int = 0
    conversations: int = 0
    agent_turns: int = 0
    judge_calls: int = 0
    input_chars: int = 0
    by_type: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Summary printed by a dry run."""
        return {
            "questions": self.questions,
            "backends": list(self.backends),
            "agents": self.agents,
            "conversations": self.conversations,
            "agent_turns": self.agent_turns,
            "judge_calls": self.judge_calls,
            "estimated_input_tokens_min": self.input_chars // CHARS_PER_TOKEN,
            "question_types": dict(sorted(self.by_type.items())),
            "note": (
                "Each agent turn also resends the agent's prompt and history, and notes "
                "agents run an idle memory pass after their conversations; real token use "
                "is several times the minimum."
            ),
        }


def load_questions(path: Path, limit: int | None) -> list[Question]:
    """Read a LongMemEval JSON file (list of items) and validate the fields used."""
    items = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        raise ValueError("a LongMemEval dataset is a JSON list of questions")
    questions = []
    for item in items[:limit]:
        sessions = item["haystack_sessions"]
        dates = item["haystack_dates"]
        if len(sessions) != len(dates):
            raise ValueError(f"{item['question_id']}: haystack_sessions and haystack_dates differ")
        questions.append(
            Question(
                question_id=str(item["question_id"]),
                question_type=str(item["question_type"]),
                question=str(item["question"]),
                answer=str(item["answer"]),
                question_date=str(item["question_date"]),
                sessions=[
                    (str(date), [{"role": t["role"], "content": t["content"]} for t in turns])
                    for date, turns in zip(dates, sessions, strict=True)
                ],
            )
        )
    return questions


def session_message(date: str, turns: list[dict[str, str]]) -> str:
    """One earlier conversation as a single user message."""
    lines = [f"This is a conversation we had on {date}. Remember what matters about me."]
    lines += [f"{turn['role']}: {turn['content']}" for turn in turns]
    return "\n".join(lines)


def question_message(question: Question) -> str:
    """The final question, asked in a new conversation."""
    return f"Today is {question.question_date}. {question.question}"


def plan_run(questions: list[Question], backends: tuple[str, ...]) -> Plan:
    """Count what a run sends; each session is one turn, then one question and one judge call."""
    plan = Plan(questions=len(questions), backends=backends)
    for question in questions:
        plan.by_type[question.question_type] = plan.by_type.get(question.question_type, 0) + 1
        chars = sum(len(session_message(date, turns)) for date, turns in question.sessions)
        chars += len(question_message(question))
        for _ in backends:
            plan.agents += 1
            plan.conversations += len(question.sessions) + 1
            plan.agent_turns += len(question.sessions) + 1
            plan.judge_calls += 1
            plan.input_chars += chars
    return plan


class CognisClient:
    """The few Cognis API calls a run needs."""

    def __init__(self, base_url: str, email: str, password: str) -> None:
        import httpx

        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=120)
        login = self.http.post(
            "/api/auth/login", json={"email": email, "password": password, "mode": "native"}
        )
        login.raise_for_status()
        self.http.headers["Authorization"] = f"Bearer {login.json()['token']}"

    def create_agent(self, agent_id: str, backend: str, model: str, executor_id: str) -> None:
        """An agent with the backend under test and nothing else that remembers."""
        response = self.http.post(
            "/api/v1/agents",
            json={
                "agent_id": agent_id,
                "name": agent_id,
                "status": "active",
                "llm_config": {"model": model},
                "execution": {"executor_id": executor_id},
                "capabilities": {"memory_backend": backend, "guardrails_backend": "none"},
            },
        )
        response.raise_for_status()

    def ask(self, agent_id: str, content: str, timeout_s: float) -> str:
        """Send one message in a new conversation and return the agent's answer."""
        created = self.http.post("/api/v1/conversations", json={"agent_id": agent_id})
        created.raise_for_status()
        conversation_id = created.json()["conversation_id"]
        sent = self.http.put(
            f"/api/v1/chat/v2/conversations/{conversation_id}/messages/{uuid.uuid4().hex}",
            json={"client_message_id": uuid.uuid4().hex, "content": content, "attachments": []},
        )
        sent.raise_for_status()
        deadline = time.monotonic() + timeout_s
        while True:
            snapshot = self.http.get(f"/api/v1/chat/v2/conversations/{conversation_id}/snapshot")
            snapshot.raise_for_status()
            body = snapshot.json()
            if not body["runtime"]["has_active_turn"] and body["queue"]["queued_count"] == 0:
                answers = [
                    item["content"]
                    for item in body["timeline"]["items"]
                    if item["kind"] == "message" and item["role"] == "assistant"
                ]
                if answers:
                    return str(answers[-1])
            if time.monotonic() > deadline:
                raise TimeoutError(f"no answer in conversation {conversation_id}")
            time.sleep(2)

    def judge(self, model: str, question: Question, response: str) -> bool:
        """Grade one answer through the inference API."""
        graded = self.http.post(
            "/v1/chat/completions",
            json={
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": JUDGE_PROMPT.format(
                            question=question.question, answer=question.answer, response=response
                        ),
                    }
                ],
            },
        )
        graded.raise_for_status()
        text: str = graded.json()["choices"][0]["message"]["content"]
        return text.strip().lower().startswith("yes")


def run(args: argparse.Namespace, questions: list[Question], backends: tuple[str, ...]) -> None:
    """Drive the instance; writes one JSON line per graded answer."""
    client = CognisClient(args.base_url, args.email, args.password)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = out / f"{args.approved_run}.jsonl"
    with results.open("a", encoding="utf-8") as sink:
        for question in questions:
            for backend in backends:
                agent_id = f"lme-{args.approved_run}-{backend}-{question.question_id}"[:64]
                client.create_agent(agent_id, backend, args.agent_model, args.executor_id)
                for date, turns in question.sessions:
                    client.ask(agent_id, session_message(date, turns), args.turn_timeout)
                if args.settle_seconds:
                    time.sleep(args.settle_seconds)
                response = client.ask(agent_id, question_message(question), args.turn_timeout)
                correct = client.judge(args.judge_model, question, response)
                sink.write(
                    json.dumps(
                        {
                            "question_id": question.question_id,
                            "question_type": question.question_type,
                            "backend": backend,
                            "correct": correct,
                        }
                    )
                    + "\n"
                )
                sink.flush()


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dataset", type=Path, help="LongMemEval JSON file, e.g. longmemeval_s.json")
    parser.add_argument("--limit", type=int, help="use only the first N questions")
    parser.add_argument("--backends", default=",".join(BACKENDS))
    parser.add_argument(
        "--approved-run",
        help="ID of the paid run the maintainer approved; without it only a dry run happens",
    )
    parser.add_argument("--base-url")
    parser.add_argument("--email")
    parser.add_argument("--password")
    parser.add_argument("--agent-model", help="model reference for the agents under test")
    parser.add_argument("--judge-model", help="model reference for grading")
    parser.add_argument("--executor-id")
    parser.add_argument("--turn-timeout", type=float, default=600)
    parser.add_argument(
        "--settle-seconds",
        type=float,
        default=0,
        help="wait before the question, e.g. for the idle memory pass of notes agents",
    )
    parser.add_argument("--out", default="longmemeval-results")
    args = parser.parse_args(argv)

    backends = tuple(name.strip() for name in args.backends.split(",") if name.strip())
    unknown = sorted(set(backends) - set(BACKENDS))
    if unknown:
        parser.error(f"unknown backend(s): {', '.join(unknown)}")
    questions = load_questions(args.dataset, args.limit)
    plan = plan_run(questions, backends)
    print(json.dumps({"dry_run": args.approved_run is None, **plan.as_dict()}, indent=2))
    if args.approved_run is None:
        return 0
    missing = [
        name
        for name in ("base_url", "email", "password", "agent_model", "judge_model", "executor_id")
        if not getattr(args, name)
    ]
    if missing:
        parser.error("a real run needs " + ", ".join(f"--{m.replace('_', '-')}" for m in missing))
    run(args, questions, backends)
    return 0


if __name__ == "__main__":
    sys.exit(main())
