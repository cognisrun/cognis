"""Strict, literal practice questions and their inert reader representation."""

from __future__ import annotations

import base64
import json
import unicodedata
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,47}$")]
Label = Annotated[str, Field(pattern=r"\S", max_length=240)]
Text = Annotated[str, Field(pattern=r"\S", max_length=800)]
MAGNITUDE = r"[0-9]{1,12}(\.[0-9]{1,9})?$"


class _Literal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Option(_Literal):
    id: Identifier
    label: Label


class Solution(_Literal):
    explanation: Text


class Single(Solution):
    answer: Identifier


class Selection(Solution):
    answer: list[Identifier] = Field(min_length=1, max_length=8)


class Numeric(Solution):
    answer: str = Field(pattern="^-?" + MAGNITUDE)
    tolerance: str = Field(pattern="^" + MAGNITUDE)


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).lower()


class Short(Solution):
    answer: list[Label] = Field(min_length=1, max_length=8)
    match: Literal["exact", "normalized"]

    @model_validator(mode="after")
    def unique(self) -> Self:
        variants = [v if self.match == "exact" else _normalized(v) for v in self.answer]
        if len(set(variants)) != len(variants) or any("\n" in v or "\r" in v for v in variants):
            raise ValueError("use distinct single-line answers")
        return self


class Question(_Literal):
    id: Identifier
    prompt: Text


class ChoiceQuestion(Question):
    options: list[Option] = Field(min_length=2, max_length=8)
    kind: Literal["single", "multiple", "ordering"]
    solution: Single | Selection

    @model_validator(mode="after")
    def check_options(self) -> Self:
        ids = [option.id for option in self.options]
        if len(set(ids)) != len(ids) or len({_normalized(o.label) for o in self.options}) != len(
            ids
        ):
            raise ValueError("use distinct option IDs and labels")
        answer = self.solution.answer
        if (self.kind == "single") != isinstance(answer, str):
            raise ValueError("single needs one option ID; multiple and ordering need an ID list")
        chosen = [answer] if isinstance(answer, str) else answer
        if len(set(chosen)) != len(chosen) or not set(chosen) <= set(ids):
            raise ValueError("answer must use distinct declared option IDs")
        if self.kind == "ordering" and (len(chosen) != len(ids) or chosen == ids):
            raise ValueError("give the full answer permutation and shuffle the displayed options")
        return self


class NumericQuestion(Question):
    kind: Literal["numeric"]
    solution: Numeric


class ShortQuestion(Question):
    kind: Literal["short"]
    solution: Short


class QuizBlock(_Literal):
    """Practice only; solutions ship in the document, not a secure exam."""

    type: Literal["quiz"]
    math: bool = False
    id: Identifier
    title: Label
    questions: list[
        Annotated[ChoiceQuestion | NumericQuestion | ShortQuestion, Field(discriminator="kind")]
    ] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def unique_questions(self) -> Self:
        if len({q.id for q in self.questions}) != len(self.questions):
            raise ValueError("question IDs must be distinct")
        return self


def reader_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Project only document containers; arbitrary data rows are not blocks."""

    def project(block: dict[str, Any]) -> dict[str, Any]:
        if block.get("type") == "quiz" and isinstance(block.get("questions"), list):
            questions = []
            for item in block["questions"]:
                if not isinstance(item, dict):
                    return block
                question = dict(item)
                if "solution" in question:
                    data = json.dumps(
                        question.pop("solution"), ensure_ascii=False, separators=(",", ":")
                    )
                    question["solution64"] = base64.b64encode(data.encode()).decode("ascii")
                questions.append(question)
            return {**block, "questions": questions}
        result = block
        for key in ("pages", "blocks", "children", "items"):
            children = block.get(key)
            if isinstance(children, list):
                projected = [
                    project(child) if isinstance(child, dict) else child for child in children
                ]
                if any(a is not b for a, b in zip(projected, children, strict=True)):
                    result = {**result, key: projected}
        return result

    return project(payload)


def without_instructions(payload: dict[str, Any]) -> dict[str, Any]:
    """The definition without the prompts and tool calls that only its owner's side runs.

    A reader starts an action by its name, so its workflow or chat prompt becomes a
    placeholder of the same kind: the page still tells the two apart. Of the document chat
    it remains known that there is one. What the chat offers a reader is in its state.
    """
    shown = dict(payload)
    if "chat" in shown:
        shown["chat"] = {}
    actions = shown.get("actions")
    if isinstance(actions, dict):
        shown["actions"] = {
            name: {**action, **({"chat": "-"} if action.get("chat") else {"workflow": "-"})}
            for name, action in actions.items()
        }
    return shown


def outside_reader_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """What a reader gets who is neither the document's owner nor a member of its project."""
    return without_instructions(reader_payload(payload))
