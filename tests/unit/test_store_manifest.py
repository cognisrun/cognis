"""Store metadata and media are validated when loading a package."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageFile

from cognis.core.packages.manifest import MANIFEST_FILENAME, ManifestError, load_package_dir


@pytest.fixture
def store_manifest() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": "test.store",
        "name": "Store Test",
        "publisher": "test",
        "version": "1.0.0",
        "license": "MIT",
        "summary": "Synthetic package",
        "config_schema": {"type": "object"},
        "resources": [],
        "store": {
            "tagline": "Synthetic package",
            "category": "developer",
            "icon": "media/icon.svg",
        },
    }


def _write_manifest(root: Path, manifest: dict[str, Any]) -> None:
    (root / MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("field", "value", "location"),
    [
        ("tagline", "x" * 81, "store.tagline"),
        ("category", "sports", "store.category"),
        ("keywords", ["x"] * 9, "store.keywords"),
        ("screenshots", [{"src": "x.png", "caption": "x"}] * 9, "store.screenshots"),
        ("screenshots", [{"src": "x.png", "caption": "x" * 81}], "store.screenshots.0.caption"),
    ],
)
def test_store_field_limits(
    tmp_path: Path, store_manifest: dict[str, Any], field: str, value: Any, location: str
) -> None:
    store_manifest["store"][field] = value
    _write_manifest(tmp_path, store_manifest)
    with pytest.raises(ManifestError, match=location.replace(".", r"\.")):
        load_package_dir(tmp_path)


@pytest.mark.parametrize(
    ("role", "filename", "content", "message"),
    [
        ("icon", "icon.svg", b"x" * (64 * 1024 + 1), "exceeds"),
        ("icon", "icon.png", b"x" * (512 * 1024 + 1), "exceeds"),
        ("banner", "banner.webp", b"x" * (1536 * 1024 + 1), "exceeds"),
        ("screenshot", "screen.jpg", b"x" * (1536 * 1024 + 1), "exceeds"),
        ("icon", "icon.svg", b"no svg", "invalid SVG"),
        ("icon", "icon.jpeg", b"", "unsupported media format"),
        ("banner", "banner.svg", b"", "unsupported media format"),
        ("screenshot", "screen.gif", b"", "unsupported media format"),
        ("screenshot", "screen.png", b"not an image", "invalid PNG"),
    ],
    ids=[
        "svg-size",
        "icon-size",
        "banner-size",
        "screen-size",
        "invalid-svg",
        "icon-format",
        "banner-format",
        "screen-format",
        "invalid-raster",
    ],
)
def test_store_media_byte_and_format_limits(
    tmp_path: Path,
    store_manifest: dict[str, Any],
    role: str,
    filename: str,
    content: bytes,
    message: str,
) -> None:
    _add_media(tmp_path, store_manifest, role, filename)
    (tmp_path / "media" / filename).write_bytes(content)
    with pytest.raises(ManifestError, match=f"{role}: .*{message}"):
        load_package_dir(tmp_path)


def _add_media(root: Path, manifest: dict[str, Any], role: str, filename: str) -> None:
    (root / "media").mkdir(exist_ok=True)
    relative = f"media/{filename}"
    if role == "screenshot":
        manifest["store"]["screenshots"] = [{"src": relative, "caption": "Screenshot"}]
    else:
        manifest["store"][role] = relative
    if role != "icon":
        (root / "media/icon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    _write_manifest(root, manifest)


@pytest.mark.parametrize(
    ("source", "requires_cognis", "error"),
    [
        ("https://example.org/apps/store-test", "0.28.0", None),
        ("https://example.org/apps/store-test", "1.2.0", None),
        ("https://example.org/apps/store-test", None, "requires_cognis 0.28.0 or later"),
        ("https://example.org/apps/store-test", "0.27.9", "requires_cognis 0.28.0 or later"),
        (None, None, "requires_cognis 0.28.0 or later"),
        (None, "0.28.0", None),
        ("http://example.org/apps/store-test", "0.28.0", r"store\.source"),
        ("javascript:alert(1)", "0.28.0", r"store\.source"),
    ],
)
def test_store_source_is_https_and_needs_a_cognis_that_reads_it(
    tmp_path: Path,
    store_manifest: dict[str, Any],
    source: str | None,
    requires_cognis: str | None,
    error: str | None,
) -> None:
    # Cognis 0.27 and older reject unknown manifest fields, so they must never be offered it.
    store_manifest["store"]["source"] = source
    if requires_cognis is not None:
        store_manifest["requires_cognis"] = requires_cognis
    _add_media(tmp_path, store_manifest, "icon", "icon.svg")
    (tmp_path / "media/icon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    if error is None:
        store = load_package_dir(tmp_path).manifest.store
        assert store is not None and store.source == source
    else:
        with pytest.raises(ManifestError, match=error):
            load_package_dir(tmp_path)


@pytest.mark.parametrize("relative", ["images/icon.svg", "media/nested/icon.svg", "icon.svg"])
def test_store_media_must_be_directly_inside_media(
    tmp_path: Path, store_manifest: dict[str, Any], relative: str
) -> None:
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    store_manifest["store"]["icon"] = relative
    _write_manifest(tmp_path, store_manifest)
    with pytest.raises(ManifestError, match="directly inside media/"):
        load_package_dir(tmp_path)


def test_store_media_cannot_alias_a_file_outside_media(
    tmp_path: Path, store_manifest: dict[str, Any]
) -> None:
    _add_media(tmp_path, store_manifest, "icon", "icon.svg")
    target = tmp_path / "icon.svg"
    target.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (tmp_path / "media/icon.svg").symlink_to(target)
    with pytest.raises(ManifestError, match="directly inside media/"):
        load_package_dir(tmp_path)


@pytest.mark.parametrize(
    ("role", "filename", "dimensions", "message"),
    [
        ("icon", "icon.png", (511, 511), "at least 512 px"),
        ("icon", "icon.webp", (512, 513), "square"),
        ("banner", "banner.png", (1584, 891), "at least 1600 px"),
        ("banner", "banner.webp", (1600, 910), "16:9 within 1%"),
        ("screenshot", "screen.jpg", (599, 700), "at least 600 px"),
    ],
)
def test_store_media_pixel_limits(
    tmp_path: Path,
    store_manifest: dict[str, Any],
    role: str,
    filename: str,
    dimensions: tuple[int, int],
    message: str,
) -> None:
    _add_media(tmp_path, store_manifest, role, filename)
    Image.new("RGB", dimensions).save(tmp_path / "media" / filename)
    with pytest.raises(ManifestError, match=f"{role}: .*{message}"):
        load_package_dir(tmp_path)


def test_store_accepts_media_at_the_pixel_limits(
    tmp_path: Path, store_manifest: dict[str, Any]
) -> None:
    _add_media(tmp_path, store_manifest, "banner", "banner.jpeg")
    _add_media(tmp_path, store_manifest, "screenshot", "screen.png")
    _add_media(tmp_path, store_manifest, "icon", "icon.webp")
    for filename, dimensions in (
        ("icon.webp", (512, 512)),
        ("banner.jpeg", (1600, 908)),
        ("screen.png", (600, 700)),
    ):
        Image.new("RGB", dimensions).save(tmp_path / "media" / filename)
    load_package_dir(tmp_path)


@pytest.mark.parametrize("load_truncated", [False, True])
@pytest.mark.parametrize(("extension", "label"), [("jpg", "JPEG"), ("png", "PNG")])
def test_store_rejects_images_with_truncated_pixel_data(
    tmp_path: Path,
    store_manifest: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    extension: str,
    label: str,
    load_truncated: bool,
) -> None:
    # WeasyPrint sets this process-global flag; validation must not depend on it.
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", load_truncated)
    filename = f"screen.{extension}"
    _add_media(tmp_path, store_manifest, "screenshot", filename)
    path = tmp_path / "media" / filename
    Image.effect_noise((800, 600), 40).convert("RGB").save(path)
    load_package_dir(tmp_path)
    path.write_bytes(path.read_bytes()[:-512])
    with Image.open(path) as image:
        assert image.size == (800, 600)
    with pytest.raises(ManifestError, match=f"screenshot: invalid {label} image"):
        load_package_dir(tmp_path)


@pytest.mark.parametrize("heading", ["## [1.0.1]", "```md\n## [1.0.0]\n```"])
def test_changelog_requires_a_real_section_for_the_manifest_version(
    tmp_path: Path, store_manifest: dict[str, Any], heading: str
) -> None:
    store_manifest["changelog_asset"] = "CHANGELOG.md"
    _write_manifest(tmp_path, store_manifest)
    (tmp_path / "CHANGELOG.md").write_text(f"# Changelog\n\n{heading}\n")
    with pytest.raises(ManifestError, match=r"missing section for 1\.0\.0"):
        load_package_dir(tmp_path)
