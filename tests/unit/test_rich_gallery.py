"""Gallery of data rows: definition, evaluation, image grant and exports."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from cognis.api.middleware import AuthenticationMiddleware
from cognis.api.routes import deliverables as deliverable_routes
from cognis.channels.rich_markdown import render_rich_markdown
from cognis.core.deliverable_links import _sign_share_token
from cognis.core.deliverable_media import image_purposes
from cognis.core.rich_data import evaluated_payload
from cognis.models.deliverable import RichPayloadValidationError, normalize_rich_payload
from cognis.models.rich_data import BlockData, DeliverableDataResponse
from cognis.models.rich_gallery import validate_rows
from cognis.rendering.deliverables import render_standalone_html
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import create_project, create_project_grant
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401
from tests.unit.test_rich_action_files import image_bytes
from tests.unit.test_rich_actions_runtime import actions, publish  # noqa: F401
from tests.unit.test_rich_purpose_table_images import _owned

QUERY = "SELECT id, image, title, caption, badge, tone FROM cars ORDER BY id"
PARAMS = {
    "car": {"type": "text", "max_length": 64},
    "pick": {"type": "enum", "options": ["a", "b"]},
    "picked": {"type": "enum", "options": {"query": "SELECT id FROM cars ORDER BY id"}},
    "many": {"type": "enum", "multiple": True, "options": ["a", "b"]},
}


def payload(block: dict | None = None, *, source: str = "art_" + "0" * 32) -> dict:
    return {
        "type": "report",
        "title": "Garage",
        "data_sources": {"cars": {"artifact": source}},
        "params": PARAMS,
        "blocks": [
            {
                "type": "gallery",
                "items": {"query": QUERY},
                "image_purpose": "car_picture",
                **(block or {}),
            }
        ],
    }


def test_query_gallery_size() -> None:
    result, _ = normalize_rich_payload(payload({"size": "hero"}))
    assert result["blocks"][0]["size"] == "hero"
    with pytest.raises(RichPayloadValidationError):
        normalize_rich_payload(payload({"size": "wide"}))


def test_query_gallery_normalizes() -> None:
    block = {
        "title": "Cars",
        "link": {"param": "car", "value": "id"},
        "empty": "No cars yet.",
        "fallback": "Your cars.",
    }
    result, _ = normalize_rich_payload(payload(block))
    assert result["blocks"][0] == {
        "type": "gallery",
        "items": {"query": QUERY},
        "image_purpose": "car_picture",
        "title": "Cars",
        "link": {"param": "car", "value": "id"},
        "empty": "No cars yet.",
        "fallback": "Your cars.",
    }


@pytest.mark.parametrize("extra", [{}, {"image_purpose": "car_picture"}])
def test_authored_gallery_is_unchanged(extra: dict) -> None:
    # Documents saved before the data form may carry an inert image_purpose: it still
    # validates, and it grants no pictures.
    gallery = {
        "type": "gallery",
        "title": "Photos",
        "items": [
            {"type": "figure", "src": "https://example.org/a.png", "alt": "A", "caption": "One"}
        ],
        **extra,
    }
    document = {"type": "report", "title": "Photos", "blocks": [gallery]}
    result, _ = normalize_rich_payload(document)
    assert result["blocks"][0] == gallery
    assert image_purposes(result) == set()


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"image_purpose": None}, "$.blocks[0]"),
        ({"image_purpose": "action_input"}, "$.blocks[0]"),
        ({"image_purpose": "Car Picture"}, "$.blocks[0]"),
        ({"link": {"param": "absent", "value": "id"}}, "$.blocks[0].link.param"),
        ({"link": {"param": "many", "value": "id"}}, "$.blocks[0].link.param"),
        ({"link": {"param": "car", "value": "id", "label": "Open"}}, "$.blocks[0].link"),
    ],
)
def test_invalid_gallery_definitions_fail(change: dict, path: str) -> None:
    document = payload()
    document["blocks"][0].update(change)
    document["blocks"][0] = {k: v for k, v in document["blocks"][0].items() if v is not None}
    with pytest.raises(RichPayloadValidationError) as error:
        normalize_rich_payload(document)
    assert error.value.path.startswith(path)


def _linked_block(kind: str, param: str) -> dict:
    link = {"param": param, "value": "id"}
    if kind == "gallery":
        return {
            "type": "gallery",
            "items": {"query": QUERY},
            "image_purpose": "car_picture",
            "link": link,
        }
    if kind == "map":
        return {"type": "map", "points": {"query": "SELECT * FROM cars"}, "link": link}
    if kind == "calendar":
        return {"type": "calendar", "events": {"query": "SELECT * FROM cars"}, "link": link}
    return {
        "type": "data_table",
        "row_key": "id",
        "columns": [{"key": "title", "label": "Car", "link": link}],
        "rows": {"query": "SELECT * FROM cars"},
    }


@pytest.mark.parametrize("kind", ["gallery", "map", "calendar", "data_table"])
@pytest.mark.parametrize("param", ["car", "pick", "picked"])
def test_links_accept_text_and_single_select_enum_params(kind: str, param: str) -> None:
    document = payload()
    document["blocks"] = [_linked_block(kind, param)]
    result, _ = normalize_rich_payload(document)
    link = result["blocks"][0].get("link") or result["blocks"][0]["columns"][0]["link"]
    assert link == {"param": param, "value": "id"}


@pytest.mark.parametrize("kind", ["gallery", "map", "calendar", "data_table"])
@pytest.mark.parametrize("param", ["many", "absent"])
def test_links_refuse_multi_select_and_unknown_params(kind: str, param: str) -> None:
    document = payload()
    document["blocks"] = [_linked_block(kind, param)]
    with pytest.raises(RichPayloadValidationError):
        normalize_rich_payload(document)


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ({"image": "photo.png", "title": "Octavia"}, "items.image"),
        ({"image": None, "title": ""}, "items.title"),
        ({"image": None}, "items.title"),
        ({"image": None, "title": "Octavia", "badge": 3}, "items.badge"),
        ({"image": None, "title": "Octavia", "tone": "loud"}, "items.tone"),
        # One rectangle instead of a list of them, three corners, reversed, outside, text.
        ({"image": None, "title": "Octavia", "regions": [1, 2, 3, 4]}, "items.regions"),
        ({"image": None, "title": "Octavia", "regions": [[1, 2, 3]]}, "items.regions"),
        ({"image": None, "title": "Octavia", "regions": [[30, 2, 10, 4]]}, "items.regions"),
        ({"image": None, "title": "Octavia", "regions": [[1, 2, 3, 101]]}, "items.regions"),
        ({"image": None, "title": "Octavia", "regions": "[[1, 2, 3, 4]]"}, "items.regions"),
    ],
)
def test_invalid_gallery_rows_fail(row: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_rows("gallery", {"items": [row]})


@pytest.mark.parametrize(
    "regions", [None, [], [[0, 0, 100, 100]], [[1.5, 2, 30, 4], [50, 60, 70, 80]]]
)
def test_gallery_regions_are_optional_rectangles_in_percent(regions: list | None) -> None:
    validate_rows("gallery", {"items": [{"image": None, "title": "Octavia"}]})
    validate_rows("gallery", {"items": [{"image": None, "title": "Octavia", "regions": regions}]})


@pytest.mark.asyncio
async def test_gallery_rows_and_their_picture_grant(actions):  # noqa: F811
    h, _, client = actions
    async with h.factory() as db:
        project = await create_project(db, owner_email=OWNER, name="Garage")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=h.agent_id, added_by=OWNER, is_default=True
        )
        await create_project_grant(
            db,
            project_id=project.project_id,
            granted_by=OWNER,
            grantee_user_email=OTHER,
            permission="member",
        )
        await db.commit()
    picture = await _owned(
        h, owner=OWNER, purpose="car_picture", content=image_bytes(), mime="image/png"
    )
    other_purpose = await _owned(
        h, owner=OWNER, purpose="coffee_image", content=image_bytes(), mime="image/png"
    )
    foreign = await _owned(
        h, owner=OTHER, purpose="car_picture", content=image_bytes(), mime="image/png"
    )
    upload = await _owned(
        h, owner=OWNER, purpose="action_input", content=image_bytes(), mime="image/png"
    )
    cars = [
        {
            "id": "c1",
            "image": picture,
            "title": "Octavia",
            "caption": "2019",
            "badge": "Oil due",
            "tone": "warning",
            "regions": [[12.5, 20, 60, 28]],
        },
        {
            "id": "c2",
            "image": None,
            "title": "Fabia",
            "caption": None,
            "badge": None,
            "tone": None,
            "regions": None,
        },
        {
            "id": "c3",
            "image": other_purpose,
            "title": "Superb",
            "caption": None,
            "badge": None,
            "tone": None,
            "regions": None,
        },
        {
            "id": "c4",
            "image": foreign,
            "title": "Kodiaq",
            "caption": None,
            "badge": None,
            "tone": None,
            "regions": None,
        },
        {
            "id": "c5",
            "image": upload,
            "title": "Enyaq",
            "caption": None,
            "badge": None,
            "tone": None,
            "regions": None,
        },
    ]
    source = await h.source(json.dumps(cars).encode(), "application/json", "cars.json")
    document = payload(
        {
            "link": {"param": "picked", "value": "id"},
            "items": {"query": "SELECT * FROM cars ORDER BY id"},
        },
        source=source.source.content_ref,
    )
    published = await publish(h, body=document, project_id=project.project_id)
    key = "media_" + picture.removeprefix("art_")

    for reader in (OWNER, OTHER):
        response = await client.get(
            f"/api/v1/deliverables/{published.deliverable_id}/data",
            headers={"x-test-user": reader},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        block = data["blocks"]["$.blocks[0]"]
        assert block["status"] == "fresh"
        # Only the owner's picture of the declared purpose survives; the rest show the
        # placeholder.
        assert block["fields"]["items"] == [
            cars[0],
            cars[1],
            {**cars[2], "image": None},
            {**cars[3], "image": None},
            {**cars[4], "image": None},
        ]
        assert set(data["media_manifest"]) == {key}
        # The linked enum's options are the evaluation's: a card links only to one of them.
        assert data["options"]["picked"] == ["c1", "c2", "c3", "c4", "c5"]
        for ref, status in (
            (picture, 200),
            (other_purpose, 404),
            (foreign, 404),
            (upload, 404),
        ):
            media = "media_" + ref.removeprefix("art_")
            url = f"/api/v1/deliverables/{published.deliverable_id}/media/{media}"
            shown = await client.get(url, headers={"x-test-user": reader})
            assert shown.status_code == status, (reader, ref)
            if status == 200:
                assert shown.content == image_bytes()

    token = _sign_share_token(
        h.store._config.signing_secret, published.deliverable_id, int(time.time()) + 60
    )
    public_app = FastAPI()
    public_app.include_router(deliverable_routes.router)
    public_app.add_middleware(AuthenticationMiddleware)
    public_app.state.session_factory = h.factory
    public_app.state.artifact_store = h.store
    public_app.state.config = SimpleNamespace(deliverable_share_link_ttl_seconds=60)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=public_app), base_url="http://test"
    ) as anonymous:
        shared = (await anonymous.get(f"/api/v1/deliverables/share/{token}/data")).json()
        assert shared["blocks"]["$.blocks[0]"]["fields"]["items"][0] == cars[0]
        for ref, status in ((picture, 200), (other_purpose, 404), (foreign, 404), (upload, 404)):
            media = "media_" + ref.removeprefix("art_")
            url = f"/api/v1/deliverables/share/{token}/media/{media}"
            assert (await anonymous.get(url)).status_code == status, ref


def test_exports_show_the_gallery_fallback_without_rows_or_pictures() -> None:
    document, _ = normalize_rich_payload(payload({"fallback": "Your cars, in the app."}))
    picture = "art_" + "1" * 32
    media = "media_" + "1" * 32
    response = DeliverableDataResponse(
        deliverable_id="dlv_garage",
        evaluated_at="2026-01-01T00:00:00Z",
        evaluator_version="test",
        source_vector={},
        params={},
        blocks={
            "$.blocks[0]": BlockData(
                status="fresh",
                fields={"items": [{"image": picture, "title": "Secret car"}]},
            )
        },
        media_manifest={media: {"artifact_ref": picture}},
    )
    exported = evaluated_payload(document, response)
    assert exported["blocks"][0]["items"] == {"query": QUERY}
    assert media not in exported["media_manifest"]
    markdown = render_rich_markdown(
        exported, title="Garage", full_view_link=None, deliverable_id="dlv_garage", fallback_text=""
    )
    row = SimpleNamespace(
        deliverable_id="dlv_garage",
        owner_email="owner@example.com",
        version=1,
        format="rich",
        title="Garage",
        content="",
        content_hash="x",
        rich_hash="y",
        rich_payload=exported,
    )
    html = render_standalone_html(row)
    assert "Your cars, in the app." in markdown and "Your cars, in the app." in html
    assert "Secret car" not in markdown and "Secret car" not in html

    without_fallback, _ = normalize_rich_payload(payload())
    note = "Picture gallery. Open the live document to view it."
    assert note in render_rich_markdown(
        without_fallback, title="Garage", full_view_link=None, deliverable_id="d", fallback_text=""
    )


LAKE = {
    "type": "figure",
    "src": "https://example.org/lake.png",
    "alt": "Lake",
    "caption": "The lake",
}


@pytest.mark.parametrize(
    "figures",
    [{"items": [LAKE], "image_purpose": "car_picture"}, {"blocks": [LAKE]}, {"children": [LAKE]}],
    ids=["items", "blocks", "children"],
)
def test_exports_keep_an_authored_gallery_with_its_figures(figures: dict) -> None:
    gallery = {"type": "gallery", "title": "Trip", **figures}
    document, _ = normalize_rich_payload({"type": "report", "title": "Trip", "blocks": [gallery]})
    markdown = render_rich_markdown(
        document, title="Trip", full_view_link=None, deliverable_id="d", fallback_text=""
    )
    html = render_standalone_html(
        SimpleNamespace(
            deliverable_id="dlv_trip",
            owner_email="owner@example.com",
            version=1,
            format="rich",
            title="Trip",
            content="",
            content_hash="x",
            rich_hash="y",
            rich_payload=document,
        )
    )
    for rendered in (markdown, html):
        assert "The lake" in rendered
        assert "Open the live document" not in rendered
