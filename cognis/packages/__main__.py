"""Build and validate packages locally with ``python -m cognis.packages``."""

from __future__ import annotations

import hashlib
import stat
from io import BytesIO
from pathlib import Path
from typing import Annotated
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import typer
import yaml

from cognis.api.package_models import ValidationIssue, ValidationReport
from cognis.core.packages.files import (
    MAX_ENTRY_BYTES,
    MAX_PACKAGE_BYTES,
    MAX_PACKAGE_ENTRIES,
    DirectoryPackageFiles,
    PackageFileError,
)
from cognis.core.packages.manifest import MANIFEST_FILENAME, PackageManifest
from cognis.core.packages.validate import validate_archive
from cognis.models.skill import SkillExportData
from cognis.tools.skill_parser import parse_skill_md
from cognis.tools.skill_service import export_cognis_package

app = typer.Typer(no_args_is_help=True)
_SKIP_NOTICE = "Skipped version-order and publisher checks (offline; no database)."


def _zip(entries: dict[str, bytes]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for path, data in sorted(entries.items()):
            info = ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return buffer.getvalue()


def _pack_skill(entries: dict[str, bytes], path: str) -> bytes:
    for candidate in ("skill.yaml", "skill.yml", "SKILL.md"):
        if candidate in entries:
            break
    else:
        raise PackageFileError(path, "a skill directory needs skill.yaml, skill.yml or SKILL.md")
    try:
        source = entries[candidate].decode("utf-8")
        raw = parse_skill_md(source) if candidate == "SKILL.md" else yaml.safe_load(source)
        skill = SkillExportData.model_validate(raw)
        assets = {
            key.removeprefix("assets/"): value
            for key, value in entries.items()
            if key not in {"skill.yaml", "skill.yml", "SKILL.md"}
        }
        # The exporter owns the skill format, but its members use wall-clock
        # timestamps. Rewrite just the ZIP container for reproducible builds.
        with ZipFile(BytesIO(export_cognis_package(skill, assets))) as archive:
            return _zip({member: archive.read(member) for member in archive.namelist()})
    except (ValueError, RecursionError, yaml.YAMLError) as exc:
        raise PackageFileError(f"{path}/{candidate}", str(exc)) from exc


def _pack_dir(root: Path, output: Path | None = None) -> bytes:
    files = DirectoryPackageFiles(root)
    entries: dict[str, bytes] = {}
    skills: dict[str, dict[str, bytes]] = {}
    paths = {path for path in files.list() if output is None or (root / path).resolve() != output}
    if len(paths) > MAX_PACKAGE_ENTRIES:
        raise PackageFileError(str(root), "the package directory exceeds 500 files")
    total = 0
    for path in sorted(paths):
        parts = path.split("/", 2)
        nested = len(parts) == 3 and parts[0] == "skills"
        if nested and f"skills/{parts[1]}.cognispkg" in paths:
            continue
        content = files.read_bytes(path, min(MAX_ENTRY_BYTES, MAX_PACKAGE_BYTES - total))
        total += len(content)
        if nested:
            skills.setdefault(parts[1], {})[parts[2]] = content
        else:
            entries[path] = content
    for local_id, skill_entries in skills.items():
        path = f"skills/{local_id}"
        entries[f"{path}.cognispkg"] = _pack_skill(skill_entries, path)
    return _zip(entries)


@app.command()
def validate(source: Annotated[Path, typer.Argument(metavar="<dir-or-archive>")]) -> None:
    """Print an offline validation report as JSON."""
    try:
        data = _pack_dir(source) if source.is_dir() else source.read_bytes()
        report = validate_archive(data)
    except (OSError, ValueError, RecursionError) as exc:
        path = exc.path if isinstance(exc, PackageFileError) else str(source)
        report = ValidationReport(
            release_digest=hashlib.sha256(b"").hexdigest(),
            errors=[ValidationIssue(path=path, message=str(exc))],
        )
    typer.echo(report.model_dump_json(indent=2))
    typer.echo(_SKIP_NOTICE, err=True)
    if not report.ok:
        raise typer.Exit(1)


@app.command()
def pack(
    directory: Annotated[Path, typer.Argument(metavar="<dir>", file_okay=False, exists=True)],
    output: Annotated[Path | None, typer.Option("-o", "--output")] = None,
) -> None:
    """Pack a directory into a deterministic .cognispkg archive."""
    try:
        if output is None:
            manifest = PackageManifest.model_validate_json(
                DirectoryPackageFiles(directory).read_bytes(MANIFEST_FILENAME, MAX_ENTRY_BYTES)
            )
            output = Path(f"{manifest.id}-{manifest.version}.cognispkg")
        data = _pack_dir(directory, output.resolve())
        output.write_bytes(data)
    except (OSError, ValueError, RecursionError) as exc:
        prefix = f"{exc.path}: " if isinstance(exc, PackageFileError) else ""
        typer.echo(f"{prefix}{exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(str(output))


if __name__ == "__main__":
    app()
