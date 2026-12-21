"""The packages API fixtures of the UI tests are real answers of the package models.

``ui/e2e/fixtures/packages-api.json`` is shared by the Playwright spec and the
Vitest component tests. Every entry must be a valid instance of the backend
models, with no key the models do not know, so the UI fixtures cannot drift
from ``cognis/api/package_models.py`` and the planner's output.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cognis.api.models import ErrorResponse
from cognis.api.package_models import (
    PackageConfigurationDetail,
    PackageConfigurationSummary,
    PackageDetail,
    PackageMakeAppPreview,
    PackageMakeAppResult,
    PackagePlan,
    PackagePlanResult,
    PackageSummary,
)
from cognis.core.packages.config_schema import validate_config
from cognis.core.packages.health import APPLY_FAILED
from cognis.core.packages.live import schedule_view
from cognis.core.packages.locales import package_catalogs, with_language_field
from cognis.core.packages.manifest import bundled_packages
from cognis.store.models import Schedule

FIXTURE = Path(__file__).resolve().parents[2] / "ui" / "e2e" / "fixtures" / "packages-api.json"


@pytest.fixture(scope="module")
def fixtures() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())  # type: ignore[no-any-return]


def reserialized(model: Any) -> Any:
    """What the API would send for the model, as JSON values."""
    return json.loads(model.model_dump_json(by_alias=True))


def test_every_catalog_and_configuration_entry_is_a_model_instance(
    fixtures: dict[str, Any],
) -> None:
    for entry in fixtures["catalog"]:
        assert reserialized(PackageSummary.model_validate(entry)) == entry
    for entry in fixtures["configurations"]:
        assert reserialized(PackageConfigurationSummary.model_validate(entry)) == entry
    for key in ("configuration", "configuration_failed", "approval"):
        assert (
            reserialized(PackageConfigurationDetail.model_validate(fixtures[key])) == fixtures[key]
        )
    assert reserialized(PackageDetail.model_validate(fixtures["package"])) == fixtures["package"]


def test_configuration_health_is_what_the_service_reports(fixtures: dict[str, Any]) -> None:
    healthy = PackageConfigurationDetail.model_validate(fixtures["configuration"])
    assert (healthy.health_status, healthy.health_issue_count) == ("ok", 0)
    assert healthy.health.model_dump() == {"status": "ok", "issues": []}
    failed = PackageConfigurationDetail.model_validate(fixtures["configuration_failed"])
    assert (failed.health_status, failed.health_issue_count) == ("error", 1)
    (issue,) = failed.health.issues
    assert (issue.code, issue.title) == ("apply_failed", "Changes didn’t finish")
    assert issue.message == APPLY_FAILED
    assert failed.status_detail == fixtures["apply"]["failed"]["operation_results"][-1]["error"]


def test_the_package_detail_carries_the_bundled_config_schema(fixtures: dict[str, Any]) -> None:
    package = fixtures["package"]
    manifest = bundled_packages()[package["id"]].manifest
    assert package["config_schema"] == manifest.config_schema
    assert package["version"] == manifest.version
    assert set(package["adopt_inputs"]) == set(manifest.adopt.inputs)  # type: ignore[union-attr]


def test_every_plan_is_a_model_instance_whose_config_satisfies_the_schema(
    fixtures: dict[str, Any],
) -> None:
    schema = fixtures["package"]["config_schema"]
    package = bundled_packages()[fixtures["package"]["id"]]
    catalogs = package_catalogs(package.manifest, package.files)
    if catalogs and catalogs.offered:
        schema = with_language_field(schema, catalogs, None)
    assert set(fixtures["plans"]) >= {
        "new", "applied", "update", "remove", "adopt", "stale", "failed",
    }  # fmt: skip
    for name, entry in fixtures["plans"].items():
        plan = PackagePlan.model_validate(entry)
        assert reserialized(plan) == entry, name
        assert [op.index for op in plan.operations] == list(range(len(plan.operations))), name
        if plan.action != "remove":
            validate_config(schema, plan.config)


def test_a_new_plan_shows_what_review_must_render(fixtures: dict[str, Any]) -> None:
    operations = fixtures["plans"]["new"]["operations"]
    assert {op["action"] for op in operations} == {"create"}
    text = json.dumps(operations)
    assert '"$new"' in text, "Review renders typed placeholders"
    assert any(op["risk"] == "runs_code" for op in operations)
    update = fixtures["plans"]["update"]["operations"]
    assert any(op["diff"] for op in update) and any(op["action"] == "noop" for op in update)
    remove = fixtures["plans"]["remove"]["operations"]
    assert {"kept", "delete"} <= {op["action"] for op in remove}
    adopt = fixtures["plans"]["adopt"]["operations"]
    assert {op["detail"] for op in adopt} >= {"unselected", "repair_provenance"}


def test_apply_results_and_applied_plans_agree(fixtures: dict[str, Any]) -> None:
    for name, entry in fixtures["apply"].items():
        result = PackagePlanResult.model_validate(entry)
        assert reserialized(result) == entry, name
    done = PackagePlanResult.model_validate(fixtures["apply"]["done"])
    applied = PackagePlan.model_validate(fixtures["plans"]["applied"])
    assert applied.status == done.status == "applied"
    assert applied.operation_results == done.operation_results
    failed = PackagePlanResult.model_validate(fixtures["apply"]["failed"])
    assert failed.status == "failed" and failed.configuration_id
    assert [item.status for item in failed.operation_results][-1] == "failed"


def test_error_bodies_are_the_api_envelope(fixtures: dict[str, Any]) -> None:
    for name, entry in fixtures["errors"].items():
        envelope = ErrorResponse.model_validate(entry["body"])
        assert envelope.error.code and 400 <= entry["status"] < 500, name
    invalid = fixtures["errors"]["invalid_config"]["body"]["error"]["details"]["errors"]
    assert all(item["path"].startswith("/") and item["message"] for item in invalid)


def test_an_app_made_from_a_document_is_a_model_instance(fixtures: dict[str, Any]) -> None:
    preview = PackageMakeAppPreview.model_validate(fixtures["make_app"]["preview"])
    made = PackageMakeAppResult.model_validate(fixtures["make_app"]["result"])
    assert reserialized(preview) == fixtures["make_app"]["preview"]
    assert reserialized(made) == fixtures["make_app"]["result"]
    # The plan adopts exactly what the preview listed, in place.
    assert [(op.kind, op.resource_id, op.action, op.detail) for op in made.plan.operations] == [
        (item.kind, item.id, "adopt", "in_place") for item in preview.adopts
    ]
    assert preview.optional and preview.summary == made.summary


def test_adopt_candidates_have_the_fields_of_a_schedule_view(fixtures: dict[str, Any]) -> None:
    ambiguous = fixtures["errors"]["adopt_ambiguous"]["body"]["error"]
    assert ambiguous["code"] == "adopt_ambiguous"
    expected = set(schedule_view(Schedule()))
    for candidates in ambiguous["details"]["candidates"].values():
        assert len(candidates) > 1
        for candidate in candidates:
            assert set(candidate) == expected
