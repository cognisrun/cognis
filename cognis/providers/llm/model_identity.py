"""Provider-independent model identity: vendor, family and version."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Provider-specific prefixes that say nothing about the model itself.
_ROUTING_PREFIXES = ("openrouter/", "bedrock/", "vertex_ai/", "ollama/", "ollama_chat/")
_VENDOR_PREFIXES = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "google",
    "gemini": "google",
    "meta-llama": "meta",
    "mistralai": "mistral",
    "qwen": "qwen",
    "deepseek": "deepseek",
    "x-ai": "xai",
}
_BEDROCK_REGION = re.compile(r"^(?:[a-z]{2}|global|apac)\.(?=[a-z-]+\.)")
_BEDROCK_SUFFIX = re.compile(r"-v\d+(?::\d+)?$")
_DATE_SUFFIX = re.compile(r"-(?:20\d{6}|20\d{2}-\d{2}-\d{2})$")
_CLAUDE = re.compile(r"^claude-(haiku|sonnet|opus|fable|mythos)-(\d+(?:[-.]\d+)*)$")
_CLAUDE_LEGACY = re.compile(r"^claude-(\d+(?:[-.]\d+)*)-(haiku|sonnet|opus)$")
_GPT_TIER = re.compile(r"^gpt-(\d+(?:\.\d+)*)-(luna|terra|sol|astra)((?:-[a-z0-9]+)*)$")
_GPT = re.compile(r"^gpt-(\d+(?:\.\d+)*)((?:-[a-z][a-z0-9]*)*)$")


@dataclass(frozen=True, order=True)
class ModelIdentity:
    """One exact model; equal identities are the same model on any provider."""

    vendor: str
    family: str
    version: tuple[int, ...] = ()

    @property
    def family_key(self) -> str:
        """The family across versions, as ``vendor/family``."""
        return f"{self.vendor}/{self.family}"

    @property
    def version_label(self) -> str:
        """The version as people write it, e.g. ``5.6``; empty without a version."""
        return ".".join(str(part) for part in self.version)

    @property
    def key(self) -> str:
        """The exact identity, e.g. ``anthropic/claude-sonnet@5.6``."""
        return f"{self.family_key}@{self.version_label}" if self.version else self.family_key


def _version(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.split(r"[-.]", value) if part)


def identify(model_id: str) -> ModelIdentity:
    """Return the identity of a model ID as any provider writes it.

    Unknown formats are their own family without a version, so they are equal only
    to the same ID on another provider.
    """
    slug = model_id.strip().lower()
    for prefix in _ROUTING_PREFIXES:
        slug = slug.removeprefix(prefix)
    vendor = ""
    head, _, rest = slug.partition("/")
    if rest and head in _VENDOR_PREFIXES:
        vendor, slug = _VENDOR_PREFIXES[head], rest
    elif rest:
        vendor, slug = head, rest
    # Bedrock: ``us.anthropic.claude-sonnet-5-6-v1:0``.
    slug = _BEDROCK_REGION.sub("", slug)
    bedrock_vendor, dot, bedrock_model = slug.partition(".")
    if dot and bedrock_vendor in _VENDOR_PREFIXES and "/" not in slug:
        vendor, slug = _VENDOR_PREFIXES[bedrock_vendor], _BEDROCK_SUFFIX.sub("", bedrock_model)
    slug = _DATE_SUFFIX.sub("", slug)
    if match := _CLAUDE.match(slug):
        return ModelIdentity("anthropic", f"claude-{match[1]}", _version(match[2]))
    if match := _CLAUDE_LEGACY.match(slug):
        return ModelIdentity("anthropic", f"claude-{match[2]}", _version(match[1]))
    if match := _GPT_TIER.match(slug):
        return ModelIdentity("openai", f"gpt-{match[2]}{match[3]}", _version(match[1]))
    if not slug.startswith("gpt-oss") and (match := _GPT.match(slug)):
        return ModelIdentity("openai", f"gpt{match[2]}", _version(match[1]))
    if slug.startswith(("gpt-", "o1", "o3", "o4", "text-embedding-", "dall-e", "tts-", "whisper")):
        vendor = vendor or "openai"
    elif slug.startswith("claude-"):
        vendor = vendor or "anthropic"
    elif slug.startswith(("gemini-", "imagen-", "veo-")):
        vendor = vendor or "google"
    return ModelIdentity(vendor or "unknown", slug)
