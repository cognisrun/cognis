"""Set up instances as their administrator and their people do it, only with the REST API.

``python seed.py a k c`` runs in the container ``helpers``. It is safe to run again.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

PASSWORD = os.environ["FED_PASSWORD"]
SHARED = Path("/run/shared")
PEOPLE = {
    "a": ("alice", "dora"),
    "k": ("bob", "erik"),
    "c": ("carol",),
    "n": ("nina", "olaf"),
}
CHAT = {
    "model_id": "scripted",
    "supports_tools": True,
    "supports_streaming": True,
    "context_window": 131072,
    "max_output_tokens": 8192,
}
EMBEDDING = {
    "model_id": "scripted-embedding",
    "model_mode": "embedding",
    "supports_embedding": True,
    "context_window": 8192,
}


class Session:
    """Somebody who is signed in to an instance."""

    def __init__(self, instance: str, person: str) -> None:
        self.http = httpx.Client(
            base_url=f"https://{instance}.example.test", verify="/run/stack/ca.pem", timeout=60
        )
        self.call(
            "POST", "/api/auth/login", {"email": f"{person}@example.com", "password": PASSWORD}
        )

    def call(self, method: str, path: str, body: Any = None, *, known: int = 0) -> Any:
        """Make a call. The status ``known`` says that an earlier run did it already."""
        answer = self.http.request(method, path, json=body)
        if answer.status_code != known:
            assert answer.is_success, f"{method} {path}: {answer.status_code} {answer.text[:500]}"
        return answer.json() if answer.content else None


def wait_for(instance: str) -> None:
    for _ in range(180):
        try:
            answer = httpx.get(
                f"https://{instance}.example.test/api/readyz", verify="/run/stack/ca.pem"
            )
            if answer.is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise SystemExit(f"{instance} does not answer")


def add_executor(owner: Session, instance: str, name: str, labels: dict[str, str]) -> None:
    executor_id = f"{instance}-{name}"
    file = SHARED / f"{executor_id}.env"
    if file.exists():
        return  # A new token would end the one that the executor uses.
    new = {
        "executor_id": executor_id,
        "name": name.capitalize(),
        "executor_type": "websocket",
        "labels": labels,
        "enabled_tool_groups": ["filesystem", "shell"],
        "is_default": name == "main",
    }
    owner.call("POST", "/api/v1/executors", new)
    token = owner.call("POST", f"/api/v1/executors/{executor_id}/token")["token"]
    file.write_text(
        f"COGNIS_EXECUTOR_TOKEN={token}\nCOGNIS_EXECUTOR_WORKDIR=/home/cognis/workspace\n"
    )


def seed(instance: str) -> None:
    wait_for(instance)
    admin = Session(instance, "admin")
    provider = {
        "provider_id": "scripted",
        "display_name": "Scripted model",
        "location": "controller",
        "backend": "litellm",
        "status": "active",
        "config": {
            "scope": "system",
            "preset": "litellm_proxy",
            "api_base": "http://helpers:8090/v1",
            "default_model": "scripted",
            "models": [CHAT, EMBEDDING],
            "auth_config": {"mode": "env", "env_var": "MODEL_KEY"},
        },
    }
    admin.call("POST", "/api/v1/llm-providers", provider, known=409)
    routes = {name: {"model": "scripted/scripted"} for name in ("default", "classifier")}
    routes |= {name: {"model": "scripted/scripted"} for name in ("compaction", "evaluator")}
    routes["auxiliary_generation"] = {"model": "scripted/scripted"}
    routes["embedding"] = {"model": "scripted/scripted-embedding"}
    admin.call("PUT", "/api/v1/model-routing", routes)
    if instance != "n":
        # Two runs within an hour send more than the default of 30 allows.
        limit = "/api/v1/settings/federation.a2a_tasks_per_principal_per_hour"
        admin.call("PUT", limit, {"value": 1000})
    for person in PEOPLE[instance]:
        account = {"email": f"{person}@example.com", "name": f"{person.capitalize()} Example"}
        account |= {"password": PASSWORD, "role": "user"}
        admin.call("POST", "/api/v1/admin/users", account, known=409)
    for person in (*PEOPLE[instance], "admin"):
        Session(instance, person).call("PUT", "/api/v1/onboarding", {"status": "dismissed"})
    owner = Session(instance, PEOPLE[instance][0])
    add_executor(owner, instance, "main", {"zone": "home"})
    if instance == "a":
        add_executor(owner, instance, "isolated", {"zone": "isolated"})
    agent = {
        "agent_id": f"{PEOPLE[instance][0]}-helper",
        "name": "Helper",
        "description": "Helps with everything at home.",
        "system_prompt": "You are the helper of the family.",
        "execution": {"executor_id": f"{instance}-main"},
        "status": "active",
        "capabilities": {"guardrails_backend": "none"},
    }
    owner.call("POST", "/api/v1/agents", agent, known=409)
    print(f"{instance}: ready")


for name in sys.argv[1:]:
    seed(name)
