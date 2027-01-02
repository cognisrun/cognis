"""Offline admission checks for a publishable Cognis package release."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from cognis.api.package_models import ValidationIssue, ValidationReport
from cognis.core.management import validate_workflow_definition
from cognis.core.packages.agent_resources import template_capability_issue, template_skill_issue
from cognis.core.packages.audiences import package_skill_id
from cognis.core.packages.catalog import derive_capabilities, static_workflow_definition
from cognis.core.packages.expressions import Evaluator
from cognis.core.packages.federated_release import FEDERATED_PUBLISHER
from cognis.core.packages.files import MAX_ENTRY_BYTES, PackageFileError, ZipPackageFiles
from cognis.core.packages.locales import catalog_findings, document_catalogs
from cognis.core.packages.manifest import (
    MANIFEST_FILENAME,
    AdoptedSpec,
    AgentSpec,
    ManifestError,
    PackageManifest,
    RichDocumentSpec,
    ScheduleSpec,
    WorkflowSpec,
    _asset_paths,
    changelog_sections,
    read_package_image,
    read_store_media,
)
from cognis.core.packages.planner import (
    adopted_document,
    fill_template,
    refuse_package_image_refs,
    set_pointer,
)
from cognis.core.packages.references import (
    literal_foreign_purposes,
    literal_id_paths,
    patch_purposes,
    purpose_namespace,
    purpose_values,
)
from cognis.core.packages.store_client import RESERVED_PUBLISHERS
from cognis.models.deliverable import normalize_required_rich_payload
from cognis.models.skill import SkillToolSpec
from cognis.tools.skill_service import normalize_skill_asset_filename, parse_cognis_package
from cognis.tools.skill_tool_file import SkillToolFileError, derive_program_tool_specs, is_tool_file

_LOCAL_SKILL_ID = re.compile(r"[a-z0-9][a-z0-9_.-]*", re.IGNORECASE | re.ASCII)
_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_CHANGELOG = "CHANGELOG.md"


def _message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        issues = error.errors(include_url=False, include_context=False, include_input=False)
        return "; ".join(
            (f"{'.'.join(map(str, issue['loc']))}: " if issue["loc"] else "") + issue["msg"]
            for issue in issues
        )
    if isinstance(error, FileNotFoundError):
        return "this file is missing"
    if isinstance(error, RecursionError):
        return "this file is nested too deeply"
    return str(error)


def _version_key(version: str) -> tuple[tuple[int, str], ...]:
    match = _VERSION.fullmatch(version)
    if match is None:
        raise ValueError(f"{version!r} is not a major.minor.patch version without leading zeroes")
    # Length then lexical order compares numeric components without integer conversion limits.
    return tuple((len(part), part) for part in match.groups())


@dataclass(frozen=True)
class StoreExpectation:
    """What the verified store index says about a release (the store rules of C3).

    They replace the instance publisher and version-order checks.
    """

    package_id: str
    version: str
    publisher: str
    requires_cognis: str | None
    executable: bool
    capabilities: list[dict[str, Any]]


def _check_store(
    manifest: PackageManifest, store: StoreExpectation, report: ValidationReport
) -> None:
    for field, actual, expected in (
        ("id", manifest.id, store.package_id),
        ("version", manifest.version, store.version),
        ("publisher", manifest.publisher, store.publisher),
        ("requires_cognis", manifest.requires_cognis, store.requires_cognis),
    ):
        if actual != expected:
            report._error(MANIFEST_FILENAME, f"the manifest {field} differs from the store index")
    if RESERVED_PUBLISHERS.fullmatch(manifest.publisher):
        report._error(MANIFEST_FILENAME, "store packages cannot use a reserved publisher")


def _check_manifest(
    files: ZipPackageFiles,
    manifest: PackageManifest,
    raw: dict[str, Any],
    report: ValidationReport,
    existing_versions: Collection[str],
    publisher: str | None,
) -> None:
    if manifest.id.startswith("cognis."):
        report._error(MANIFEST_FILENAME, "the cognis. prefix is reserved for bundled packages")
    if manifest.publisher == FEDERATED_PUBLISHER and publisher != FEDERATED_PUBLISHER:
        report._error(
            MANIFEST_FILENAME, "the fed. prefix is reserved for apps from other Cognis instances"
        )
    if publisher is not None and manifest.publisher != publisher:
        report._error(MANIFEST_FILENAME, "the package publisher does not match your publisher ID")
    try:
        version = _version_key(manifest.version)
        if any(version <= _version_key(existing) for existing in existing_versions):
            report._error(
                MANIFEST_FILENAME, "the version must be newer than every published version"
            )
    except ValueError as exc:
        report._error(MANIFEST_FILENAME, str(exc))
    if manifest.adopt is not None:
        report._error(
            MANIFEST_FILENAME,
            "apps from Cognis Store or a project can't take over existing documents or "
            "setups: remove the adopt section (only apps that come with Cognis can adopt)",
        )
    if manifest.adopted and not manifest.publisher.startswith("local."):
        report._error(
            MANIFEST_FILENAME,
            "only your own personal apps (publisher local.<you>) can adopt existing "
            "documents, data, workflows and schedules: remove adopt from the resources",
        )
    if manifest.adopted and manifest.app and manifest.app.personal_only:
        # personal_only hides an app's documents from everyone they are shared with;
        # adopting must leave the person's documents exactly as they are.
        report._error(
            MANIFEST_FILENAME,
            "an app that adopts existing documents can't be personal_only: remove one of them",
        )

    paths = _asset_paths(raw)
    paths.append("README.md")
    paths.extend(
        path
        for path in (
            manifest.description_asset,
            manifest.changelog_asset,
            manifest.agent_brief_asset,
            manifest.app.icon.asset if manifest.app else None,
        )
        if path is not None
    )
    for path in dict.fromkeys(paths):
        try:
            if not files.exists(path):
                report._error(path, "the manifest references a file that is missing")
        except PackageFileError as exc:
            report._error(path, str(exc))
    for path in dict.fromkeys((_CHANGELOG, manifest.changelog_asset or _CHANGELOG)):
        try:
            sections = changelog_sections(files.read_text(path))
            if not any(version == manifest.version for version, _, _ in sections):
                report._error(path, f"add a changelog section for version {manifest.version}")
        except (OSError, ValueError, RecursionError) as exc:
            report._error(path, _message(exc))

    for image in manifest.images:
        try:
            read_package_image(files, image, icon=image.name == manifest.icon_image)
        except ValueError as exc:
            report._error(image.path, str(exc))
    store = manifest.store
    if store is None:
        report._error(MANIFEST_FILENAME, "add a store listing with a tagline, category and icon")
        return
    media: list[tuple[str, Literal["icon", "banner", "screenshot"]]] = [(store.icon, "icon")]
    if store.banner is not None:
        media.append((store.banner, "banner"))
    media.extend((image.src, "screenshot") for image in store.screenshots)
    for path, kind in media:
        try:
            read_store_media(files, path, kind)
        except ValueError as exc:
            report._error(path, str(exc))


def _check_skill(
    content: bytes, members: Mapping[str, bytes], path: str, report: ValidationReport
) -> list[SkillToolSpec]:
    # The ordinary import parser deliberately drops auto_load and malformed
    # authored tools. Check the original YAML fields before calling it.
    skill_member = "skill.yaml" if "skill.yaml" in members else "skill.yml"
    source = f"{path}!/{skill_member}"
    try:
        if skill_member not in members:
            raise ValueError("the skill must include skill.yaml")
        raw = yaml.safe_load(members[skill_member].decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("the skill YAML must be a mapping")
        if raw.get("auto_load", False) is not False:
            report._error(
                path, "this skill turns itself on for every agent; packages can't do that"
            )
        for field in ("id", "skill_id"):
            if isinstance(raw.get(field), str) and raw[field].casefold().startswith("pkg."):
                report._error(source, "skill IDs inside a package cannot start with pkg.")
        raw_tools = raw.get("tools") or []
        if not isinstance(raw_tools, list):
            raise ValueError("skill tools must be a list")
        for entry in raw_tools:
            if (
                isinstance(entry, dict)
                and isinstance(recipe := entry.get("recipe"), dict)
                and recipe.get("mode") in ("script", "command")
            ):
                report._error(source, "packages cannot use legacy script or command recipes")
        # A skill's asset manifest cannot request repeated reads of a single member.
        refs = raw.get("asset_manifest") or []
        if not isinstance(refs, list) or len(refs) > len(members):
            raise ValueError("the skill asset manifest must list each asset at most once")
        seen: set[str] = set()
        for ref in refs:
            if not isinstance(ref, dict) or not isinstance(ref.get("filename"), str):
                raise ValueError("each skill asset reference must have a filename")
            name = normalize_skill_asset_filename(ref["filename"])
            if name in seen:
                raise ValueError(f"the skill asset manifest lists {name!r} more than once")
            seen.add(name)
        skill, _ = parse_cognis_package(content)
        archived_assets = {
            name.removeprefix("assets/"): value
            for name, value in members.items()
            if name.startswith("assets/")
        }
        if any(name.split("/", 1)[0].casefold() == "media" for name in archived_assets):
            report._error(
                path, "media/ is reserved for the package's store listing, not skill assets"
            )
        imported = {asset["filename"] for asset in skill["assets"]}
        for name in archived_assets.keys() - imported:
            if is_tool_file(name):
                report._error(
                    f"{path}!/assets/{name}", "this program tool must be listed as a skill asset"
                )
        specs = derive_program_tool_specs(
            {name: archived_assets[name] for name in imported},
            reserved_names={tool["name"] for tool in skill["tools"]},
        )
    except SkillToolFileError as exc:
        report._error(f"{path}!/assets/{exc.filename}", f"line {exc.line}: {exc.reason}")
        return []
    except (KeyError, ValueError, yaml.YAMLError, RecursionError, TypeError) as exc:
        report._error(source, _message(exc))
        return []
    for tool in specs:
        assert tool.recipe is not None and tool.recipe.program is not None
        if tool.recipe.program.credentials:
            report._error(
                f"{path}!/assets/{tool.recipe.entry}",
                "this program tool asks for credentials; packages can't receive credentials",
            )
    return specs


def _check_skills(
    files: ZipPackageFiles, manifest: PackageManifest, report: ValidationReport
) -> dict[str, list[SkillToolSpec]]:
    specs: dict[str, list[SkillToolSpec]] = {}
    seen: set[str] = set()
    declared = set(manifest.skills)
    for local_id in manifest.skills:
        if local_id.casefold().startswith("pkg."):
            report._error(MANIFEST_FILENAME, "skill IDs inside a package cannot start with pkg.")
        elif not _LOCAL_SKILL_ID.fullmatch(local_id):
            report._error(MANIFEST_FILENAME, f"{local_id!r} is not a local skill ID")
        elif local_id.casefold() in seen:
            report._error(MANIFEST_FILENAME, f"the skill {local_id!r} is listed twice")
        elif f"skills/{local_id}.cognispkg" not in files.skill_archives:
            report._error(
                f"skills/{local_id}.cognispkg", "the manifest lists a skill that is missing"
            )
        seen.add(local_id.casefold())
    for path, members in files.skill_archives.items():
        local_id = path.removeprefix("skills/").removesuffix(".cognispkg")
        if local_id.casefold().startswith("pkg."):
            report._error(path, "skill IDs inside a package cannot start with pkg.")
        if local_id not in declared:
            report._error(path, "this skill archive is not listed in the manifest")
        specs[local_id] = _check_skill(
            files.read_bytes(path, MAX_ENTRY_BYTES), members, path, report
        )
    report.executable |= any(specs.values())
    return specs


def _check_workflow(
    resource: WorkflowSpec, files: ZipPackageFiles, report: ValidationReport
) -> dict[str, Any] | None:
    source = MANIFEST_FILENAME
    if isinstance(resource.definition, dict) and isinstance(resource.definition.get("$asset"), str):
        source = resource.definition["$asset"]
    if resource.shared:
        report._error(
            MANIFEST_FILENAME, f"workflow {resource.key!r}: only bundled workflows can be shared"
        )
    try:
        definition = static_workflow_definition(resource, files.read_text)
        if not isinstance(definition, dict):
            raise ValueError("a workflow definition must be an object")
        validated = validate_workflow_definition(definition)
    except (ValueError, OSError, LookupError, TypeError, RecursionError) as exc:
        report._error(source, f"workflow {resource.key!r}: {_message(exc)}")
        return None
    report.executable |= any(
        step["type"] in {"program", "tool_call"} for step in validated["steps"]
    )
    return definition


def _check_catalogs(
    manifest: PackageManifest, files: ZipPackageFiles, report: ValidationReport
) -> None:
    findings = catalog_findings(manifest, files)
    for path, message in findings.errors:
        report._error(path, message)
    for path, message in findings.warnings:
        issue = ValidationIssue(path=path, message=message)
        if issue not in report.warnings:
            report.warnings.append(issue)


def _check_rich(
    resource: RichDocumentSpec,
    manifest: PackageManifest,
    files: ZipPackageFiles,
    report: ValidationReport,
) -> None:
    try:
        catalogs = document_catalogs(resource, manifest, files)
    except (ManifestError, ValueError, OSError, RecursionError):
        return  # reported by _check_catalogs

    evaluator = Evaluator(files.read_text)
    try:
        template = files.read_text(resource.template)
        bindings = evaluator.evaluate(resource.bindings, {}, static_only=True)
        # Setup resolves ``pkg:<name>`` to the file it saves; any file ID will do here.
        images = {image.name: "art_" + "0" * 32 for image in manifest.images}
        svg_icon = None
        if (icon := manifest.icon_image) is not None:
            _, mime_type = read_package_image(files, manifest.image(icon), icon=True)
            svg_icon = icon if mime_type == "image/svg+xml" else None
        for language in catalogs.tags:
            document = fill_template(
                template, catalogs.text(language), bindings, images, header_only=svg_icon
            )
            if isinstance(document, dict):
                report.executable |= bool(document.get("actions"))
            for patch in resource.patches:
                pointer = patch.get("path")
                if patch.get("op") not in {"add", "replace"} or not isinstance(pointer, str):
                    raise ValueError("a Rich patch needs a path and an add or replace operation")
                refuse_package_image_refs(patch.get("value"), f"patch {pointer}")
                value = evaluator.evaluate(patch.get("value"), {}, static_only=True)
                if pointer == "/actions" or pointer.startswith("/actions/"):
                    report.executable |= value is not None or isinstance(patch.get("value"), dict)
                if value is not None:
                    set_pointer(document, pointer, value)
            _, warnings = normalize_required_rich_payload(document)
            for message in warnings:
                issue = ValidationIssue(path=resource.template, message=message)
                if issue not in report.warnings:
                    report.warnings.append(issue)
    except (ValueError, OSError, LookupError, TypeError, RecursionError) as exc:
        report._error(resource.template, f"invalid Rich template: {_message(exc)}")


def _check_adopted_template(
    resource: AdoptedSpec,
    manifest: PackageManifest,
    files: ZipPackageFiles,
    report: ValidationReport,
) -> None:
    """An adopted document's template must be a Rich payload the app can write
    (``planner.adopted_document``). It counts toward no capability and does not make
    the release executable: like the app's other adopted objects, its actions are the
    owner's own."""
    assert resource.template is not None
    try:
        # Setup resolves ``pkg:<name>`` to the file it saves; any file ID will do here.
        images = {image.name: "art_" + "0" * 32 for image in manifest.images}
        svg_icon = None
        if (icon := manifest.icon_image) is not None:
            _, mime_type = read_package_image(files, manifest.image(icon), icon=True)
            svg_icon = icon if mime_type == "image/svg+xml" else None
        adopted_document(files.read_text(resource.template), images, svg_icon)
    except (ValueError, OSError, LookupError, TypeError, RecursionError) as exc:
        report._error(resource.template, f"invalid Rich template: {_message(exc)}")


_LITERAL_ID = (
    "names a document by its ID or holds a link Cognis can't check. Links in published "
    "apps must point to a document by its ID; name the app's own documents through "
    "res.<key>.id and the person's through a pick field"
)


def _foreign_label(label: str | None, package_id: str) -> str:
    namespace = purpose_namespace(package_id)
    own = (
        f"Use the app's own label {namespace!r} or {namespace}__<name>"
        if namespace
        else "The app's ID has no file label of its own"
    )
    if label is None:
        return f"saves a file without a purpose, which gives it a shared label. {own}"
    return f"uses the file label {label!r}, which is not the app's own. {own}"


def _label_defaults(schema: Any, pointer: str) -> list[tuple[str, Any]]:
    """The file labels config schema defaults hold at any depth (``purpose_values`` of
    every ``default``): a patch can put such a value where it grants or labels files."""
    if not isinstance(schema, dict):
        return []
    found = (
        list(purpose_values(schema["default"], f"{pointer}/default")) if "default" in schema else []
    )
    for name, child in (schema.get("properties") or {}).items():
        found += _label_defaults(child, f"{pointer}/properties/{name}")
    if "items" in schema:
        found += _label_defaults(schema["items"], f"{pointer}/items")
    return found


# Agent settings a published package may set only to a literal value: guardrails and
# approvals the reviewer reads in the manifest, not an expression's outcome.
_LITERAL_AGENT_SETTINGS = ("guardrails_backend", "approval_mode")


def _check_agent(resource: AgentSpec, manifest: PackageManifest, report: ValidationReport) -> None:
    """A published agent gets only the settings and skills the template allowlist names
    (``agent_resources``; the plan checks computed values again)."""
    name = f"agent {resource.key!r}"
    capabilities = resource.capabilities
    if (
        capabilities is not None
        and not isinstance(capabilities, dict)
        or (isinstance(capabilities, dict) and any(key.startswith("$") for key in capabilities))
    ):
        report._error(MANIFEST_FILENAME, f"{name} must list its capabilities one by one")
    else:
        for key, value in sorted((capabilities or {}).items()):
            computed = isinstance(value, dict)
            if computed and key in _LITERAL_AGENT_SETTINGS:
                issue: str | None = f"may not set {key} to a computed value"
            else:
                issue = template_capability_issue(key, None if computed else value)
            if issue:
                report._error(MANIFEST_FILENAME, f"{name} {issue}")
    release_skills = {package_skill_id(manifest.id, local) for local in manifest.skills}
    for skill in resource.skills:
        if issue := template_skill_issue(skill.skill_id, release_skills=release_skills):
            report._error(MANIFEST_FILENAME, f"{name} {issue}")


def _check_literal_ids(
    raw: dict[str, Any], files: ZipPackageFiles, report: ValidationReport
) -> None:
    """A release names documents only through references, never by ID, and uses only
    its own file labels and those the person chooses (E1).

    Checks every resource, the files it reads (templates, legacy labels and ``$asset``
    files), the catalogs whose texts fill them, and the config schema and adopt section,
    whose values can reach a resource; and the defaults of file label fields.
    """
    package_id = str(raw.get("id") or "")
    for index, resource in enumerate(raw.get("resources") or []):
        if not isinstance(resource, dict):
            continue
        name = f"resource {resource.get('key')!r}"
        # An adopted object is named by its ID: that is what a personal app adopts (and only
        # a personal app may adopt, _check_manifest). An adopted document's template is
        # the owner's own document, which names what its owner put in it.
        adopted = "adopt" in resource
        named = {key: value for key, value in resource.items() if key != "adopt"}
        for pointer in literal_id_paths(named):
            report._error(MANIFEST_FILENAME, f"{name} at /resources/{index}{pointer} {_LITERAL_ID}")
        assets = _asset_paths(resource) + [
            path
            for path in (None if adopted else resource.get("template"), resource.get("labels"))
            if isinstance(path, str)
        ]
        labels = literal_foreign_purposes(purpose_values(resource), package_id)
        labels |= literal_foreign_purposes(patch_purposes(resource.get("patches")), package_id)
        for pointer, label in labels.items():
            report._error(
                MANIFEST_FILENAME,
                f"{name} at /resources/{index}{pointer} {_foreign_label(label, package_id)}",
            )
        for path in dict.fromkeys(assets):
            try:
                text = files.read_text(path)
            except (OSError, LookupError, ValueError):
                continue  # reported where the file is used
            try:
                content = json.loads(text)
            except ValueError:
                pointers = ["/"] if literal_id_paths(text) else []
                content = None
            else:
                # A legacy labels file holds texts by message key, not URLs by key.
                pointers = literal_id_paths(content, catalog=path == resource.get("labels"))
            for pointer in pointers:
                report._error(path, f"{name} at {pointer} {_LITERAL_ID}")
            labels = literal_foreign_purposes(purpose_values(content), package_id)
            for pointer, label in labels.items():
                report._error(path, f"{name} at {pointer} {_foreign_label(label, package_id)}")
    for section in ("config_schema", "adopt"):
        for pointer in literal_id_paths(raw.get(section)):
            report._error(MANIFEST_FILENAME, f"/{section}{pointer} {_LITERAL_ID}")
    defaults = _label_defaults(raw.get("config_schema"), "/config_schema")
    for pointer, label in literal_foreign_purposes(iter(defaults), package_id).items():
        report._error(
            MANIFEST_FILENAME, f"the default at {pointer} {_foreign_label(label, package_id)}"
        )
    for path in files.list("locales/"):
        try:
            texts = json.loads(files.read_text(path))
        except (OSError, LookupError, ValueError):
            continue  # reported by _check_catalogs
        for pointer in literal_id_paths(texts, catalog=True):
            report._error(path, f"text at {pointer} {_LITERAL_ID}")


def validate_archive(
    data: bytes,
    *,
    existing_versions: Collection[str] = (),
    publisher: str | None = None,
    store: StoreExpectation | None = None,
) -> ValidationReport:
    """Validate a release without running its code or accessing a database.

    With ``store`` the release must also match its store index entry: manifest
    identity, ``requires_cognis``, ``executable`` and capabilities.
    """
    report = ValidationReport(release_digest=hashlib.sha256(data).hexdigest())
    try:
        files = ZipPackageFiles(data)
    except PackageFileError as exc:
        report._error(exc.path, str(exc))
        return report
    try:
        raw = json.loads(files.read_text(MANIFEST_FILENAME))
        manifest = PackageManifest.model_validate(raw)
        report.package_id = manifest.id
        report.version = manifest.version
        _check_manifest(files, manifest, raw, report, existing_versions, publisher)
        if store is not None:
            _check_store(manifest, store, report)
    except (OSError, ValueError, RecursionError) as exc:
        report._error(MANIFEST_FILENAME, _message(exc))
        return report

    tools = _check_skills(files, manifest, report)
    definitions = []
    _check_catalogs(manifest, files, report)
    _check_literal_ids(raw, files, report)
    workflows = [resource for resource in manifest.resources if isinstance(resource, WorkflowSpec)]
    for resource in manifest.resources:
        if isinstance(resource, WorkflowSpec):
            if (definition := _check_workflow(resource, files, report)) is not None:
                definitions.append(definition)
        elif isinstance(resource, RichDocumentSpec):
            _check_rich(resource, manifest, files, report)
        elif isinstance(resource, AdoptedSpec) and resource.template is not None:
            _check_adopted_template(resource, manifest, files, report)
        elif isinstance(resource, AgentSpec):
            _check_agent(resource, manifest, report)
        elif isinstance(resource, ScheduleSpec):
            target = resource.workflow_id
            if not any(
                target == {"$eval": f"res.{workflow.key}.id"}
                or isinstance(target, str)
                and target == workflow.workflow_id
                for workflow in workflows
            ):
                report._error(
                    MANIFEST_FILENAME,
                    f"schedule {resource.key!r} must target a workflow in this release",
                )
    report.capabilities = derive_capabilities(manifest, tools, definitions)
    if store is not None:
        if report.executable != store.executable:
            report._error(
                MANIFEST_FILENAME, "whether the app runs programs differs from the store index"
            )
        if [item.model_dump(mode="json") for item in report.capabilities] != store.capabilities:
            report._error(MANIFEST_FILENAME, "the capabilities differ from the store index")
    report.ok = not report.errors
    return report
