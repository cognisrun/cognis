"""What a published package may hold under a ``url`` key."""

from __future__ import annotations

from cognis.core.packages.references import foreign_paths, literal_id_paths

LINK = "links/Kq3vT9xLmP2rY7wZ"


def map_block(**popup: object) -> dict[str, object]:
    return {"type": "map", "title": "Places", "popup": popup}


def test_a_map_popup_button_names_a_column_not_a_link() -> None:
    document = {"pages": [{"blocks": [map_block(actions=[{"label": "Maps", "url": "maps_url"}])]}]}

    assert literal_id_paths(document) == []
    assert foreign_paths(document, []) == []


def test_a_url_anywhere_else_is_still_checked_as_a_link() -> None:
    # The column name of a map button is exempt; a link in the same block is not.
    document = {
        "type": "map",
        "title": "Places",
        "popup": {"actions": [{"label": "Maps", "url": "maps_url"}]},
        "image": {"url": LINK},
    }
    assert literal_id_paths(document) == ["/image/url"]
    # Only a map block's popup button names a column.
    other = {"type": "image", "popup": {"actions": [{"url": LINK}]}}
    assert literal_id_paths(other) == ["/popup/actions/0/url"]
    # A link in a Markdown destination inside the popup is a link, whatever its key.
    markdown = map_block(actions=[{"label": "[Help](links/Kq3vT9xLmP2rY7wZ)", "url": "maps_url"}])
    assert literal_id_paths(markdown) == ["/popup/actions/0/label"]
