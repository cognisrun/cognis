"""Package languages: the ``locales/<tag>.json`` catalogs and the platform ``language`` field.

A catalog is a flat ``key → text`` object. ``default_language`` names the catalog that has
every key; the others may be partial and fall back per key. Templates use the catalogs
through ``${t:key}`` and ``${q:key}`` (``planner.fill_template``). A package with more than
one catalog gets a ``language`` field in its setup form.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.packages.files import PackageFiles
from cognis.core.packages.manifest import (
    MANIFEST_FILENAME,
    ManifestError,
    PackageManifest,
    RichDocumentSpec,
    _asset_paths,
)
from cognis.store.queries import get_user_ui_state_value

LOCALES_DIR = "locales/"
LANGUAGE_FIELD = "language"
# The account preferences the web app keeps its own display language in.
USER_PREFERENCES_STATE_KEY = "ui.preferences"
LANGUAGE_TAG = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
# The placeholders a catalog fills outside a Rich template, where ``${name}`` bindings
# have no meaning: ``${t:key}`` as is, ``${q:key}`` quoted for a SQL string literal.
_CATALOG_PLACEHOLDER = re.compile(r"\$\{([tq]):([a-z_]+)\}")
# Store listing keys a catalog may hold besides the ones templates use.
STORE_KEYS = ("store.name", "store.tagline", "store.summary")
STORE_SCREENSHOT = "store.screenshot."


@dataclass(frozen=True)
class Catalogs:
    """The catalogs of a package (or of one legacy ``labels`` file), default first."""

    default: str
    texts: dict[str, dict[str, str]]
    # Whether the setup form offers the language; a legacy labels file never does.
    offered: bool
    # The text whose digest decides whether a templated document is re-rendered.
    digest_text: str

    @property
    def tags(self) -> list[str]:
        """The catalog tags, default first."""
        return list(self.texts)

    def text(self, language: str) -> dict[str, str]:
        """The catalog of ``language`` with the default catalog filling its missing keys."""
        return {**self.texts[self.default], **self.texts[language]}

    @property
    def digest(self) -> str:
        """The digest of the catalogs as a templated document's update source records it."""
        return hashlib.sha256(self.digest_text.encode()).hexdigest()


def _flat(value: Any, path: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise ManifestError(f"{path}: a catalog maps keys to text")
    return value


def catalog_paths(files: PackageFiles) -> dict[str, str]:
    """The ``locales/`` catalogs of a package by tag."""
    found: dict[str, str] = {}
    for path in files.list(LOCALES_DIR.rstrip("/")):
        name = path.removeprefix(LOCALES_DIR)
        if "/" in name or not name.endswith(".json") or not LANGUAGE_TAG.fullmatch(name[:-5]):
            raise ManifestError(f"{path}: name catalogs locales/<language tag>.json")
        found[name[:-5]] = path
    return found


def package_catalogs(manifest: PackageManifest, files: PackageFiles) -> Catalogs | None:
    """The package's ``locales/`` catalogs, or None when it has none."""
    paths = catalog_paths(files)
    if not paths:
        if manifest.default_language is not None:
            raise ManifestError("default_language: add the locales/ catalogs it names")
        return None
    default = manifest.default_language
    if default is None or default not in paths:
        raise ManifestError("default_language: name one of the locales/ catalogs")
    order = [default, *sorted(tag for tag in paths if tag != default)]
    texts = {tag: _flat(json.loads(files.read_text(paths[tag])), paths[tag]) for tag in order}
    # The bundled Journal's former labels file had exactly this form (default first, two
    # spaces, raw UTF-8), so its setups keep their recorded document digest.
    digest_text = json.dumps(texts, indent=2, ensure_ascii=False) + "\n"
    return Catalogs(default, texts, len(texts) > 1, digest_text)


def document_catalogs(
    spec: RichDocumentSpec, manifest: PackageManifest, files: PackageFiles
) -> Catalogs:
    """The catalogs a Rich document renders with.

    A release published before ``locales/`` (Cognis 0.24) names a per-document ``labels``
    file and a literal ``language``; it renders exactly as it did there. Remove this once
    the Cognis Store has republished its apps with ``locales/`` (planned as their 1.0.1)
    and no setup is pinned to a release that uses ``labels``.
    """
    if spec.labels is None:
        catalogs = package_catalogs(manifest, files)
        if catalogs is None:
            raise ManifestError(f"{spec.key}: add locales/ catalogs for its template")
        return catalogs
    text = files.read_text(spec.labels)
    labels = json.loads(text)
    if not isinstance(labels, dict) or not labels:
        raise ManifestError(f"{spec.key}: labels map languages to texts")
    # The language may be an expression (the planner evaluates it); a literal one leads.
    default = spec.language if isinstance(spec.language, str) else next(iter(labels))
    if default not in labels:
        raise ManifestError(f"{spec.key}: include labels for the language {default!r}")
    texts = {
        tag: _flat(labels[tag], spec.labels)
        for tag in [default, *(tag for tag in labels if tag != default)]
    }
    return Catalogs(default, texts, False, text)


@dataclass
class CatalogFindings:
    """What a package's catalogs get wrong (errors) or leave out (warnings), by file."""

    errors: list[tuple[str, str]]
    warnings: list[tuple[str, str]]


def catalog_findings(manifest: PackageManifest, files: PackageFiles) -> CatalogFindings:
    """Check the catalogs against each other, the templates and the assets that use them."""
    findings = CatalogFindings([], [])
    legacy = [
        spec for spec in manifest.resources if isinstance(spec, RichDocumentSpec) and spec.labels
    ]
    try:
        catalogs = package_catalogs(manifest, files)
    except (ManifestError, ValueError, OSError) as exc:
        findings.errors.append((LOCALES_DIR, str(exc)))
        return findings
    if legacy and catalogs is not None:
        findings.errors.append((MANIFEST_FILENAME, "use either locales/ or labels files, not both"))
    for spec in legacy:
        findings.warnings.append(
            (spec.labels or MANIFEST_FILENAME, "labels files are replaced by locales/ catalogs")
        )
        try:
            document_catalogs(spec, manifest, files)
        except (ManifestError, ValueError, OSError) as exc:
            findings.errors.append((spec.labels or MANIFEST_FILENAME, str(exc)))
    if catalogs is None:
        for resource in manifest.resources:
            if isinstance(resource, RichDocumentSpec) and resource.labels is None:
                findings.errors.append(
                    (
                        resource.template,
                        "add locales/ catalogs and default_language for this template",
                    )
                )
        return findings
    if LANGUAGE_FIELD in manifest.config_schema.get("properties", {}) and catalogs.offered:
        findings.errors.append(
            (MANIFEST_FILENAME, "config_schema: Cognis adds the language field itself")
        )
    known = set(catalogs.texts[catalogs.default])
    screenshots = len(manifest.store.screenshots) if manifest.store else 0
    listing_keys = {*STORE_KEYS, *(f"{STORE_SCREENSHOT}{n}" for n in range(1, screenshots + 1))}
    if stray := sorted(key for key in known if "." in key and key not in listing_keys):
        findings.errors.append(
            (
                f"{LOCALES_DIR}{catalogs.default}.json",
                f"not store listing keys: {', '.join(stray)}",
            )
        )
    if manifest.description_asset:
        # README.md -> README.<tag>.md beside it.
        translated = re.compile(
            re.escape(readme_path(manifest.description_asset, "TAG")).replace("TAG", "(.+)")
        )
        for path in files.list():
            match = translated.fullmatch(path)
            if match and LANGUAGE_TAG.fullmatch(match[1]) and match[1] not in catalogs.texts:
                findings.errors.append(
                    (path, f"there is no locales/{match[1]}.json for this README")
                )
    for tag, texts in catalogs.texts.items():
        path = f"{LOCALES_DIR}{tag}.json"
        if unknown := sorted(set(texts) - known):
            findings.errors.append(
                (path, f"keys the {catalogs.default} catalog does not have: {', '.join(unknown)}")
            )
        if missing := sorted(known - set(texts)):
            findings.warnings.append(
                (path, f"falls back to {catalogs.default} for: {', '.join(missing)}")
            )
    used: dict[str, set[str]] = {}
    for path in _templated_paths(manifest):
        try:
            used[path] = catalog_keys(files.read_text(path))
        except (OSError, ValueError):
            continue  # a missing file is reported where the manifest references it
    used[MANIFEST_FILENAME] = catalog_keys(files.read_text(MANIFEST_FILENAME))
    for path, keys in used.items():
        if unknown := sorted(keys - known):
            findings.errors.append(
                (
                    path,
                    f"uses keys the {catalogs.default} catalog does not have: {', '.join(unknown)}",
                )
            )
    return findings


def _templated_paths(manifest: PackageManifest) -> list[str]:
    paths = [
        spec.template
        for spec in manifest.resources
        if isinstance(spec, RichDocumentSpec) and spec.labels is None
    ]
    return list(
        dict.fromkeys(
            [
                *paths,
                *manifest.action_exports.values(),
                *_asset_paths(manifest.model_dump(by_alias=True)),
            ]
        )
    )


def check_catalogs(manifest: PackageManifest, files: PackageFiles) -> None:
    """Refuse a bundled package whose catalogs are wrong (its warnings are for authors)."""
    findings = catalog_findings(manifest, files)
    if findings.errors:
        path, message = findings.errors[0]
        raise ManifestError(f"{manifest.id}: {path}: {message}")


def localize(text: str, catalog: dict[str, str]) -> str:
    """Fill ``${t:key}`` and ``${q:key}`` in package text; other ``${...}`` stays as is."""

    def one(match: re.Match[str]) -> str:
        value = catalog[match[2]]
        return value.replace("'", "''") if match[1] == "q" else value

    return _CATALOG_PLACEHOLDER.sub(one, text)


def catalog_keys(text: str) -> set[str]:
    """The catalog keys a text uses."""
    return {match[2] for match in _CATALOG_PLACEHOLDER.finditer(text)}


def language_field(catalogs: Catalogs, default: str) -> dict[str, Any]:
    """The setup form field the platform adds to a package with several catalogs."""
    return {
        "type": "string",
        "title": "Language",
        "description": "The language of the app's documents and the labels it adds to your data.",
        "enum": catalogs.tags,
        "default": default,
    }


def match_language(tags: list[str], wanted: str | None) -> str | None:
    """The tag of ``tags`` for ``wanted`` (a person's Cognis language), if there is one.

    A regional tag matches its language (``cs-CZ`` picks ``cs``) when there is no tag
    for the region.
    """
    if wanted:
        lowered = {tag.lower(): tag for tag in tags}
        for candidate in (wanted.lower(), wanted.split("-", 1)[0].lower()):
            if candidate in lowered:
                return lowered[candidate]
    return None


def preferred_language(catalogs: Catalogs, wanted: str | None) -> str:
    """``wanted`` when the package has it, else its default."""
    return match_language(catalogs.tags, wanted) or catalogs.default


@dataclass(frozen=True)
class ListingText:
    """A package's store listing in one language; None keeps the manifest's text."""

    name: str | None
    tagline: str | None
    description_md: str | None
    # By screenshot position.
    captions: list[str | None]


def readme_path(description_asset: str, tag: str) -> str:
    """The translated README next to ``description_asset`` (``README.cs.md``)."""
    stem, dot, suffix = description_asset.rpartition(".")
    return f"{stem}.{tag}.{suffix}" if dot else f"{description_asset}.{tag}"


def listing_text(
    manifest: PackageManifest, files: PackageFiles, wanted: str | None
) -> ListingText | None:
    """The listing in ``wanted`` from the ``store.*`` catalog keys and ``README.<tag>.md``.

    A package without a catalog for ``wanted`` shows its default language. Each text
    falls back on its own: to the default catalog (``README.<default>.md``), then, as
    None, to the manifest's. None when the package has no catalogs.
    """
    catalogs = package_catalogs(manifest, files)
    if catalogs is None:
        return None
    tag = match_language(catalogs.tags, wanted) or catalogs.default
    texts = catalogs.text(tag)
    description = None
    if manifest.description_asset:
        for candidate in dict.fromkeys((tag, catalogs.default)):
            readme = readme_path(manifest.description_asset, candidate)
            if files.exists(readme):
                description = files.read_text(readme)
                break
    screenshots = manifest.store.screenshots if manifest.store else []
    return ListingText(
        name=texts.get("store.name"),
        tagline=texts.get("store.tagline"),
        description_md=description,
        captions=[
            texts.get(f"{STORE_SCREENSHOT}{number}") for number in range(1, len(screenshots) + 1)
        ],
    )


async def person_language(factory: Callable[[], AsyncSession], owner: str) -> str | None:
    """The language the person chose for Cognis (Settings, Display), or None for ``auto``.

    ``auto`` follows the browser, which the server does not know; packages then use
    their ``default_language``.
    """
    async with factory() as db:
        value = await get_user_ui_state_value(db, owner, USER_PREFERENCES_STATE_KEY)
    display = (value or {}).get("display") if isinstance(value, dict) else None
    language = display.get("language") if isinstance(display, dict) else None
    if not isinstance(language, str) or language.strip() in {"", "auto"}:
        return None
    return language.strip()


def with_language_field(
    schema: dict[str, Any], catalogs: Catalogs | None, default: str | None
) -> dict[str, Any]:
    """``schema`` with the platform ``language`` field when the package offers a choice."""
    if catalogs is None or not catalogs.offered:
        return schema
    language = preferred_language(catalogs, default)
    return {
        **schema,
        "properties": {
            **schema.get("properties", {}),
            LANGUAGE_FIELD: language_field(catalogs, language),
        },
    }
