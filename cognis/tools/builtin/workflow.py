"""Built-in workflow tool definitions.

These tools are controller-injected into the LLM prompt by the agent loop.
They are NOT dispatched through the executor or tool router. The definitions
here exist solely for visibility on the Tools page and tool registry.
"""

from __future__ import annotations

import copy
from typing import Any

from cognis.core.usage.query_models import UsageToolArguments
from cognis.models.credential import AGENT_CREDENTIAL_KINDS
from cognis.models.deliverable import (
    CANONICAL_CHART_BLOCK_SCHEMA,
    CHART_COLORS_SCHEMA,
    DASHBOARD_PRESENTATION_DESCRIPTOR,
    DASHBOARD_SKELETON,
    METRIC_STAT_PROPERTIES_SCHEMA,
    PRODUCT_COMPARISON_BLOCK_SCHEMA,
    PULSE_DAILY_SKELETON,
    PULSE_PRESENTATION_DESCRIPTOR,
    PULSE_WRITE_DELIVERABLE_SCHEMA,
    RICH_BLOCK_MAX_DEPTH,
    RICH_DECIMALS_SCHEMA,
    RICH_DELIVERABLE_MAX_BLOCKS,
    RICH_DELIVERABLE_MAX_BYTES,
    RICH_DELIVERABLE_MAX_QUERIES,
    RICH_FOLLOW_UPS_SCHEMA,
    RICH_MEDIA_INPUT_SCHEMA,
    RICH_NUMBER_FORMAT_SCHEMA,
    RICH_PAGE_MAX_BLOCKS,
    RICH_PAGE_MAX_QUERIES,
    SUPPORTED_RICH_BLOCK_TYPES,
    VIEWER_ACCENT_SCHEMA,
    VIEWER_HEADER_SCHEMA,
    rich_pages_input_schema,
)
from cognis.models.document_chat import (
    ChatDeclaration,
    DocumentActionRunArguments,
    DocumentReadArguments,
    DocumentReviseArguments,
    DocumentWorkArguments,
)
from cognis.models.feedback import FeedbackPacketReference
from cognis.models.feedback_tools import (
    CommentReplyArguments,
    FeedbackReadArguments,
    FeedbackRecordArguments,
)
from cognis.models.rich_actions import (
    ACTION_ADAPTER,
    COPY_TEXT_LIMIT,
    ROW_ACTIONS_ADAPTER,
    RowAction,
)
from cognis.models.rich_calendar import CalendarBlock
from cognis.models.rich_custom import CustomBlock
from cognis.models.rich_data import (
    PARAMETER_ADAPTER,
    Binding,
    DataSource,
    Query,
    inline_schema,
)
from cognis.models.rich_explainer import DESCRIPTOR, LEVELS
from cognis.models.rich_gallery import GalleryQueryBlock
from cognis.models.rich_genealogy import (
    FamilyTreeBlock,
    PersonGridBlock,
    PersonProfileBlock,
    PhotoGridBlock,
)
from cognis.models.rich_items import ActionHistoryBlock, ItemFilterBlock
from cognis.models.rich_keymap import SHORTCUTS_ADAPTER
from cognis.models.rich_map import MapBlock
from cognis.models.rich_native import NativeBlock
from cognis.models.rich_proposal import ProposalBlock, WorkListBlock
from cognis.models.rich_quiz import QuizBlock
from cognis.models.rich_step_timer import StepTimerBlock
from cognis.models.rich_video import VideoBlock
from cognis.models.tool import (
    NativeToolDefinition,
    NativeToolOperation,
    ToolMutationKind,
    ToolSource,
    declared_default_semantics,
)
from cognis.models.tool import (
    ToolDefinition as BaseToolDefinition,
)
from cognis.rendering.value_format import UNIT_CATEGORIES

ToolDefinition = NativeToolDefinition

_SOURCE = ToolSource(type="builtin")
QUERY_USAGE_TOOL = ToolDefinition(
    name="query_usage",
    description=(
        "Read content-free observed usage, costs, performance, provider quota history "
        "or retained sessions/requests/attempts with the current user's Usage UI "
        "visibility. Personal scope covers all of the user's usage across agents; "
        "project scope needs a project the user can view; admin scope needs a "
        "usage-admin user. Provider quota history needs provider ownership or admin "
        "scope. Best-effort capture is not a complete billing ledger. Unsupported and "
        "expired data is explicit."
    ),
    parameters=UsageToolArguments.model_json_schema(),
    source=_SOURCE,
    category="usage",
    profile_group="system",
    read_only=True,
    examples=[
        UsageToolArguments.model_validate(
            {
                "request": {
                    "operation": "query",
                    "query": {
                        "start": "2026-01-01T00:00:00Z",
                        "end": "2026-01-02T00:00:00Z",
                    },
                }
            }
        ).model_dump(mode="json", exclude_unset=True)
    ],
)
_PACKAGE_ID = {
    "type": "string",
    "description": "Package ID from package_list, for example cognis.journal.",
}
PACKAGE_LIST_TOOL = ToolDefinition(
    name="package_list",
    description=(
        "List the installed packages (apps such as the Journal) and the user's own "
        "configurations of them with their status, plus the apps Cognis Store offers "
        "(store_packages, listing metadata only; store_status says if the store could be read) "
        "and the apps that people on trusted Cognis instances offer (instance_packages; "
        "instances says which ones answered). offered_to_instances names the user's own apps "
        "that are offered there."
    ),
    parameters={"type": "object", "properties": {}, "required": []},
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=True,
)
PACKAGE_GET_TOOL = ToolDefinition(
    name="package_get",
    description=(
        "Read one package: its description, config schema, adopt inputs, the resources "
        "it manages, the agent brief for helping the user set it up, and the user's "
        "configurations. Read configuration_id instead for one configuration's current "
        "config and resources, and its update (installed_version, whether a newer release "
        "is on offer as offered_version, and waiting_for_ok when that update needs the "
        "user's OK first). A Cognis Store app the user has not got yet reads as its "
        "store listing: versions with release_digest, capabilities and whether this "
        "Cognis can install them. An app from another Cognis instance reads as its listing "
        "with inspected: what its newest version can do, read from its archive here. Cognis "
        "Store did not review such an app."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "configuration_id": {
                "type": "string",
                "description": "A configuration (pcfg_...) of the package to read instead.",
            },
        },
        "required": ["package_id"],
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=True,
)
PACKAGE_PLAN_TOOL = ToolDefinition(
    name="package_plan",
    description=(
        "Compute a plan to set up (configure without configuration_id), reconfigure, "
        "adopt an existing deployment, or remove a package configuration for the user. "
        "It only computes and saves the plan: nothing is created, changed or deleted "
        "until package_apply applies it (or the user does in the app). Returns the plan "
        "ID, plan_hash and its operations; an invalid config returns the failing paths. "
        "adopt: input names to IDs (Journal: journal; any revision ID of the document "
        "works) and, after an adopt_ambiguous result, select: slot to the schedule ID "
        "to keep. unchanged counts operations already managed and as wanted (not listed); "
        "adopted counts existing objects already as wanted that applying only starts to "
        "manage (listed as adopt). remove with trash_data true also moves the app's "
        "documents, data files and pictures, made or adopted, to Trash (restorable "
        "there); what something outside the app uses or other people share is listed "
        "as kept with the reason. While a setup is installed its documents, data, "
        "workflows and schedules belong to the app: deleting them, revising its "
        "documents, changing tables or views of its data, or editing or deleting its "
        "workflows and schedules fails with resource_owned_by_app (with app and "
        "configuration_id); change the app or remove it instead. Rows, document actions "
        "and turning a schedule on or off stay allowed."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "action": {"type": "string", "enum": ["configure", "adopt", "remove"]},
            "configuration_id": {
                "type": "string",
                "description": "The configuration to reconfigure or remove.",
            },
            "config": {
                "type": "object",
                "description": (
                    "Config values for the package's config_schema. Omit to keep a "
                    "configuration's current values or to derive them when adopting."
                ),
            },
            "adopt": {
                "type": "object",
                "description": (
                    "Adopt inputs by name (see adopt_inputs of package_get; any revision ID of a "
                    "document works) and an optional select map."
                ),
            },
            "project_id": {
                "type": "string",
                "description": (
                    "Create a new setup (configure without configuration_id, or adopt) in "
                    "this project. Needs member role; agents in config must be assigned "
                    "to the project."
                ),
            },
            "trash_data": {
                "type": "boolean",
                "default": False,
                "description": (
                    "remove only: also move the app's documents, data files and pictures "
                    "to Trash. Only when the user asked to delete the app's data."
                ),
            },
        },
        "required": ["package_id", "action"],
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
)
_PLAN_ID = {"type": "string", "description": "The plan ID (pplan_...) from package_plan."}
PACKAGE_APPLY_TOOL = ToolDefinition(
    name="package_apply",
    description=(
        "Apply one of the user's pending package plans exactly as package_plan returned "
        "it: pass its plan_id and plan_hash. Creates, changes or removes the resources "
        "the plan lists (data, access for agents, workflows, schedules, documents) and "
        "returns the plan's final status with the result of each operation that changed "
        "something (unchanged counts the operations that were already as wanted and ran "
        "nothing). A plan that no "
        "longer matches the live resources returns plan_stale with nothing changed; "
        "compute a new plan. Schedules you create or change get this chat's authority, "
        "as with manage_schedules. If needs_owner_approval lists schedules, ask the "
        "person to approve the app in Cognis before relying on scheduled runs."
    ),
    parameters={
        "type": "object",
        "properties": {
            "plan_id": _PLAN_ID,
            "plan_hash": {
                "type": "string",
                "description": "The plan_hash package_plan returned for this plan.",
            },
        },
        "required": ["plan_id", "plan_hash"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    # Guardrails admit every apply, as for the other management tools; an agent's
    # allow rule does not skip them.
    non_bypassable=True,
    mutation_kind="execute",
    side_effects=[
        "Creates, changes or removes the package's workflows, schedules, agent access, "
        "settings and documents as the plan lists; data and documents are never deleted."
    ],
    timeout_seconds=300,
)
PACKAGE_DISCARD_TOOL = ToolDefinition(
    name="package_discard",
    description=(
        "Discard one of the user's pending package plans; nothing else changes. Use it "
        "for a plan the user decided against. A plan that had already expired comes back "
        "with status expired instead of discarded."
    ),
    parameters={
        "type": "object",
        "properties": {"plan_id": _PLAN_ID},
        "required": ["plan_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="update",
)


def _setup_operation(
    action: str,
    summary: str,
    kind: str,
    properties: dict[str, Any] | None = None,
    *,
    example: dict[str, Any] | None = None,
    side_effects: tuple[str, ...] = (),
) -> NativeToolOperation:
    """One action of ``cognis_setup``, selected by its ``action`` value."""
    mutation_kind = ToolMutationKind(kind)
    return NativeToolOperation(
        operation=action,
        summary=summary,
        mutation_kind=mutation_kind,
        input_schema={
            "type": "object",
            "properties": {"action": {"type": "string", "const": action}, **(properties or {})},
            "required": ["action"],
            "additionalProperties": False,
        },
        semantics=declared_default_semantics(mutation_kind),
        examples=[{"action": action, **(example or {})}],
        side_effects=list(side_effects),
    )


SETUP_TOOL = ToolDefinition(
    name="cognis_setup",
    description=(
        "The person's Cognis setup and Doctor. get: setup progress, their choices, their main "
        "assistant and the starters on offer. update: start or run setup again, move to a step, "
        "record starters, time zone and language, finish or dismiss it. set_main_assistant: "
        "which of the person's own agents quick switch opens and Fix it asks. doctor_run: check "
        "for real (one call per model grade, a tool run on each executor, services and apps); "
        "it costs a few model calls. doctor_report: the last result. notices: open system "
        "notices with their subjects. Changes only in the person's own chat, and only when they "
        "asked. Letting an assistant manage Cognis is theirs alone to turn on, in Settings."
    ),
    parameters={},
    # Each action is its own operation, so a read is declared a read (plan mode, read-only
    # profiles and the guardrails' declaration in ``guardrail_effects``).
    native_operations=[
        _setup_operation("get", "Setup progress, choices, main assistant and starters.", "read"),
        _setup_operation(
            "update",
            "Start or run setup again, move to a step, record starters, time zone and "
            "language, finish or dismiss it.",
            "update",
            {
                "change": {
                    "type": "string",
                    "enum": ["start", "step", "complete", "dismiss"],
                    "description": "For update.",
                },
                "step": {
                    "type": "string",
                    "enum": ["models", "executor", "assistant", "starters", "chat"],
                },
                "starters": {"type": "array", "items": {"type": "string"}, "maxItems": 20},
                "timezone": {
                    "type": "string",
                    "maxLength": 64,
                    "pattern": "^[A-Za-z0-9_+./-]+$",
                    "description": "An IANA time zone, such as Europe/Prague.",
                },
                "language": {
                    "type": "string",
                    "maxLength": 64,
                    "pattern": "^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$",
                    "description": "A BCP-47 language tag, such as cs or en-GB.",
                },
            },
            example={"change": "step", "step": "starters"},
            side_effects=("Changes the person's setup progress and choices.",),
        ),
        _setup_operation(
            "set_main_assistant",
            "Which of the person's own agents quick switch opens and Fix it asks.",
            "update",
            {"agent_id": {"type": "string", "description": "For set_main_assistant."}},
            example={"agent_id": "assistant"},
            side_effects=("Changes the person's main assistant.",),
        ),
        _setup_operation(
            "doctor_run",
            "Check for real: one call per model grade, a tool run on each executor, "
            "services and apps.",
            "update",
            side_effects=(
                "Spends inference: a few model calls, one per model grade. Runs a tool on "
                "each executor and records a new Doctor report.",
            ),
        ),
        _setup_operation("doctor_report", "The last Doctor result.", "read"),
        _setup_operation("notices", "Open system notices with their subjects.", "read"),
    ],
    source=_SOURCE,
    category="system",
    profile_group="system",
    read_only=False,
    timeout_seconds=600,
)
PACKAGE_CHECK_TOOL = ToolDefinition(
    name="package_check",
    description=(
        "Run the checks of an integration setup (a connection such as a mail, calendar "
        "or chat service) and return whether each works: ok, failed with an error code, "
        "or needs_authorization (the person signs in again in the service's settings). "
        "A check renews the sign-in with the service's sign-in provider and lists the "
        "service's tools with it; it calls no tool of the service. Run it after setting up or changing a connection, and when "
        "an app that uses it reports trouble. Only for a setup the user owns."
    ),
    parameters={
        "type": "object",
        "properties": {
            "configuration_id": {
                "type": "string",
                "description": "The integration setup (pcfg_...) to check.",
            },
        },
        "required": ["configuration_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="update",
)
PACKAGE_STATUS_TOOL = ToolDefinition(
    name="package_status",
    description=(
        "Set the one short status line an installed app shows on the dashboard, for "
        "example 'Evening · tomorrow 07:00 parcel'. Plain text, 1 to 80 characters, no "
        "markup. A line older than 18 hours is no longer shown, so an app sets it each "
        "time its state changes. Only for a setup the user owns; it does not change the "
        "app itself."
    ),
    parameters={
        "type": "object",
        "properties": {
            "configuration_id": {
                "type": "string",
                "description": "The setup (pcfg_...) whose line to set.",
            },
            "text": {"type": "string", "minLength": 1, "maxLength": 80},
            "tone": {
                "type": "string",
                "enum": ["neutral", "attention"],
                "default": "neutral",
                "description": "attention marks a line the user should notice.",
            },
        },
        "required": ["configuration_id", "text"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="update",
)
_VERSION = {"type": "string", "description": "A release version, for example 1.0.0."}
_AUDIENCE = {
    "type": "string",
    "enum": ["user", "project", "instance"],
    "description": (
        "user: the user themselves (default). project: make it available to a project "
        "the user manages (project_id). instance: make it available to everyone in "
        "this Cognis (admins)."
    ),
}
_AUDIENCE_PROJECT = {
    "type": "string",
    "description": "The project ID, when audience is project.",
}
PACKAGE_PUBLISH_TOOL = ToolDefinition(
    name="package_publish",
    description=(
        "Publish a package archive (.cognispkg, made with `python -m cognis.packages "
        "pack` and saved with artifact_publish) as a new release in this Cognis. With "
        "validate_only=true it only checks the archive and returns the report (ok, "
        "errors, warnings, capabilities) without publishing; fix every error and check "
        "again. Publishing returns the same report and the new listing; a version can "
        "be published only once. visibility: private (only the publisher), projects or "
        "people (with targets: project IDs or user emails or usernames) or everyone. Publishing "
        "does not install it for anyone. offer_to_instances offers the app to the Cognis "
        "instances that this one trusts, or ends that; people there then get their own copy. "
        "Give it with an archive, or with package_id alone for an app that is published "
        "already. It needs a release with visibility everyone, and offering only works in the "
        "user's own chat when they asked for it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "archive_artifact_id": {
                "type": "string",
                "description": "The artifact (art_...) holding the package archive.",
            },
            "package_id": {
                **_PACKAGE_ID,
                "description": "Without an archive: the user's published app to change the offer of.",
            },
            "offer_to_instances": {
                "type": "boolean",
                "description": "Offer the app to trusted Cognis instances (true) or stop (false).",
            },
            "visibility": {
                "type": "string",
                "enum": ["private", "projects", "people", "everyone"],
                "description": "Who can see the release. Default private.",
            },
            "targets": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Project IDs (projects) or user emails or usernames (people).",
            },
            "validate_only": {
                "type": "boolean",
                "description": "Check the archive and publish nothing.",
            },
        },
        "required": [],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="create",
    side_effects=[
        "Publishes a package release in this Cognis (validate_only does not).",
        "With offer_to_instances: lets people on trusted Cognis instances get the app.",
    ],
)
PACKAGE_EXPORT_TOOL = ToolDefinition(
    name="package_export",
    description=(
        "Return the source of a package release the user can see as a downloadable "
        "file (a .cognispkg archive: the package directory zipped) with its artifact_id "
        "and version; the newest version unless version is given. For the user's own app "
        "it is the app's source file itself. Edit it anywhere and import it again with "
        "package_release (source_artifact_id). Apps from Cognis Store or another Cognis "
        "instance are not exported."
    ),
    parameters={
        "type": "object",
        "properties": {"package_id": _PACKAGE_ID, "version": _VERSION},
        "required": ["package_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="create",
)
PACKAGE_INSTALL_TOOL = ToolDefinition(
    name="package_install",
    description=(
        "Get a published package release for the user (audience user), or make it "
        "available to a project they manage or to everyone. Getting a package lets its "
        "skills and programs run for the user, so it only works in the user's own chat "
        "when they asked for it; otherwise it returns consent_required and the user "
        "gets it in the Store. Installing does not set anything up: use package_plan "
        "and package_apply for that. Apps from Cognis Store or another Cognis instance "
        "install the same way, from a version that is offered now."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "version": _VERSION,
            "audience": _AUDIENCE,
            "project_id": _AUDIENCE_PROJECT,
            "release_digest": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
                "description": (
                    "The release_digest of the version you showed the user; the install "
                    "is refused (pending_changed) when the release differs."
                ),
            },
        },
        "required": ["package_id", "version"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    non_bypassable=True,
    mutation_kind="create",
    side_effects=["Lets the package's skills and programs run for the audience."],
)
PACKAGE_UPDATE_TOOL = ToolDefinition(
    name="package_update",
    description=(
        "Move the audiences the user manages (their own, their projects', everyone's) "
        "to a newer release. It applies at once when the release declares no new "
        "capability; otherwise the update waits for the user's OK (pending_version). "
        "accept=true gives that OK and, like package_install, only works in the user's "
        "own chat when they asked for it. It accepts exactly the audiences you name in "
        "`expected` (each with the version it started from, as shown to the user); it is "
        "refused if those are not the audiences waiting now, and `expected` may be "
        "left out only when exactly one audience is waiting. Setups keep their release "
        "until a new plan is applied."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "version": _VERSION,
            "accept": {
                "type": "boolean",
                "description": "Also accept the update waiting for the user's OK.",
            },
            "expected": {
                "type": "array",
                "description": (
                    "With accept: the audiences the user reviewed, each with the version "
                    "it started from."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "audience": _AUDIENCE,
                        "project_id": _AUDIENCE_PROJECT,
                        "from_version": _VERSION,
                    },
                    "required": ["from_version"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["package_id", "version"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    non_bypassable=True,
    mutation_kind="update",
    side_effects=["Lets a newer release's skills and programs run for the audience."],
)
PACKAGE_UNINSTALL_TOOL = ToolDefinition(
    name="package_uninstall",
    description=(
        "Remove the user's own copy of a package, or a project's or everyone's "
        "availability that the user manages. It is refused (in_use) while a setup "
        "would lose its only covering audience; remove those setups first with "
        "package_plan action remove (trash_data true also moves their data to Trash)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "audience": _AUDIENCE,
            "project_id": _AUDIENCE_PROJECT,
        },
        "required": ["package_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    mutation_kind="delete",
)
_ADOPTED_IDS = {
    "type": "array",
    "items": {"type": "string"},
    "maxItems": 50,
}
PACKAGE_MAKE_APP_TOOL = ToolDefinition(
    name="package_make_app",
    description=(
        "Make an app from one of the user's own Rich documents, or a new version of the "
        "app it already is. The app is a personal package (an owner-only local.* release "
        "only the user sees) that adopts, exactly as they are: the document, the data "
        "files its live data reads, and the workflows and schedules found to keep that "
        "data current. Adopting never changes, copies or deletes them; removing the app "
        "later (package_plan action remove, then package_apply) lets them go as they "
        "are. preview=true only reads: it returns what the app adopts (adopts), "
        "workflows and schedules that only mention the data (optional, adopted only "
        "when you name them in include) and what cannot be adopted (left_out, with "
        "why); decide the optional ones from their reason before making the app. "
        "Without preview it writes the package source to a file the user owns, "
        "publishes the release, gets it for the user and creates the setup plan; it "
        "returns every adopted object, plan_id, plan_hash and the review link. Nothing "
        "is adopted until package_apply applies the plan (or the user does in Cognis). "
        "Getting an app is the user's decision, so making one only works in the user's "
        "own chat when they asked for it (consent_required otherwise)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "document_id": {
                "type": "string",
                "description": "Any revision ID (dlv_...) of the user's own Rich document.",
            },
            "preview": {
                "type": "boolean",
                "description": "Return what the app would adopt and write nothing.",
            },
            "include": {
                **_ADOPTED_IDS,
                "description": "IDs from optional to adopt too.",
            },
            "exclude": {
                **_ADOPTED_IDS,
                "description": "Workflow or schedule IDs from adopts to leave out.",
            },
            "icon": {
                "type": "string",
                "description": (
                    "The app's icon instead of the document's: a picture the user can "
                    "read (img_... or art_..., PNG, JPEG or WebP) or a Lucide icon name. "
                    "Changes only the app, never the document."
                ),
            },
        },
        "required": ["document_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    non_bypassable=True,
    mutation_kind="create",
    side_effects=[
        "Writes the app's package source to a file the user owns, publishes an owner-only "
        "personal release, gets it for the user and creates a setup plan (preview writes "
        "nothing). It adopts nothing until the plan is applied, and never changes, copies "
        "or deletes the adopted document, data, workflows or schedules."
    ],
)
PACKAGE_RELEASE_TOOL = ToolDefinition(
    name="package_release",
    description=(
        "Release the next version of one of the user's own apps (a local.* package they "
        "published or made from a document) from its source, and plan the "
        "update of each of their setups of it. The source is either source_artifact_id "
        "(a .cognispkg archive, e.g. from package_export, edited anywhere) or files: "
        "text files by path (cognis-package.json, documents/*.rich.json, schema/*.sql, "
        "...) written over the app's current source; null deletes a file. version "
        "defaults to the next patch version (or the source's own when it is newer); a "
        "missing changelog section is added. It validates first: a failing source "
        "returns validation_failed with the report (file path and message) and writes "
        "nothing. It then saves the source as the next revision of the app's source "
        "file, publishes the version and returns one plan per setup. It never applies: "
        "show the user each plan and apply with package_apply only when they ask. "
        "waiting_for_ok means the version needs new capabilities: the user accepts it "
        "(package_update accept) before setups can move. source_in_trash means the "
        "app's source file is in Trash: the user restores it first. Only in the user's "
        "own chat when they asked (consent_required otherwise)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "package_id": _PACKAGE_ID,
            "source_artifact_id": {
                "type": "string",
                "description": "The artifact (art_...) holding the whole package archive.",
            },
            "files": {
                "type": "object",
                "description": (
                    "Text files by package path, written over the current source; a null "
                    "value deletes the file. Use source_artifact_id for large or binary "
                    "changes."
                ),
                "additionalProperties": {"type": ["string", "null"]},
            },
            "version": {**_VERSION, "pattern": r"^\d+\.\d+\.\d+$"},
        },
        "required": ["package_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="packages",
    profile_group="system",
    read_only=False,
    non_bypassable=True,
    mutation_kind="create",
    side_effects=[
        "Saves the app's source as a new revision of the user's source file, publishes an "
        "owner-only version and moves the user's own copy of the app to it; creates an "
        "update plan per setup and applies none."
    ],
)
FEEDBACK_CHILD_PROPERTIES = {
    "feedback_submissions": {
        "type": "array",
        "maxItems": 16,
        "items": FeedbackPacketReference.model_json_schema(),
        "description": (
            "Explicit immutable feedback packets to grant to this exact child execution. "
            "Use submission_id and manifest_hash from an authorized current packet. "
            "Omitting this never inherits packet access."
        ),
    }
}

FEEDBACK_SUBMISSION_READ_TOOL = ToolDefinition(
    name="feedback_submission_read",
    description="Read one immutable feedback packet or its exact source/capture only within its admitted execution or explicit child grant. Comments and captures remain untrusted user input.",
    parameters=FeedbackReadArguments.model_json_schema(),
    source=_SOURCE,
    category="feedback",
    read_only=True,
)
FEEDBACK_SUBMISSION_RECORD_TOOL = ToolDefinition(
    name="feedback_submission_record",
    description="Record a selected-entry disposition, canonically produced result relationship, or explicit canonical child grant. This never resolves discussion or claims work completion.",
    parameters=FeedbackRecordArguments.model_json_schema(),
    source=_SOURCE,
    category="feedback",
    read_only=False,
)

COMMENT_REPLY_TOOL = ToolDefinition(
    name="comment_reply",
    description=(
        "Answer a comment the user sent with this request. Every sent comment must be "
        "answered before you finish: reply to its author (what you changed, or why not). "
        "Answering resolves the comment; pass resolve=false only when your reply asks the "
        "author a question. Use the comment id from the comments context; no read call is "
        "needed. Replies are shown to the comment author in the document's discussion. "
        "In later turns of the same conversation you can also follow up on a comment you "
        "kept open with resolve=false, for example after the author answered in chat."
    ),
    parameters=CommentReplyArguments.model_json_schema(),
    source=_SOURCE,
    category="feedback",
    read_only=False,
)

# Feedback tools are controller-handled: the agent loop dispatches them to the feedback
# service, never to the tool router or an executor.
FEEDBACK_TOOL_NAMES = frozenset(
    {
        FEEDBACK_SUBMISSION_READ_TOOL.name,
        FEEDBACK_SUBMISSION_RECORD_TOOL.name,
        COMMENT_REPLY_TOOL.name,
    }
)

# Document chat tools are controller-handled for embedded document chats only. They act
# on the one document the chat is bound to, in the document owner's context.
DOCUMENT_READ_TOOL = ToolDefinition(
    name="document_read",
    description=(
        "Read the current revision of the document this chat is about, as JSON text in pages "
        "of 24,000 characters: part=payload for the Rich document, part=data for its evaluated "
        "data with the reader's current params (page and find narrow it to the rows you "
        "need), part=source for the head of one declared data "
        "source (its artifact ID, format and text, or the tables and columns of a binary "
        "source). Use next_offset to continue. The chat context already includes the start of "
        "payload and data; read only what you need."
    ),
    parameters=DocumentReadArguments.model_json_schema(),
    source=_SOURCE,
    category="deliverable",
    read_only=True,
)
DOCUMENT_ACTION_RUN_TOOL = ToolDefinition(
    name="document_action_run",
    description=(
        "Run one action declared by this document for its chat, on behalf of the reader, with "
        "the same admission, permissions and rate limits as the reader pressing the button. "
        "Run an action only when the reader asked for its effect. Returns the run status; the "
        "document updates when the run finishes."
    ),
    parameters=DocumentActionRunArguments.model_json_schema(),
    source=_SOURCE,
    category="deliverable",
    read_only=False,
)
DOCUMENT_WORK_TOOL = ToolDefinition(
    name="document_work",
    description=(
        "Agents' work on this document's rows, for its owner, with the same checks as the "
        "buttons of the row. list: the work with its state and the operations it takes now "
        "(work_id: one with its whole result). start: press a verb on a row; when that row and "
        "verb already have work, finished work included, it is returned instead (started=false). "
        "send: write to idle work, which also continues finished work. answer: give the owner's "
        "answer to its question. retry: run failed work again. stop: end it. Do any of these "
        "except list only when the owner asked for it."
    ),
    parameters=DocumentWorkArguments.model_json_schema(),
    source=_SOURCE,
    category="deliverable",
    read_only=False,
)
DOCUMENT_REVISE_TOOL = ToolDefinition(
    name="document_revise",
    description=(
        "Revise this document: the result becomes its next revision, which every reader sees. "
        "Use literal edits for prose or an RFC 6902 JSON Patch for structure. Actions, chat "
        "and data_sources cannot change. Fails when the document changed meanwhile; read it "
        "again and retry once."
    ),
    parameters=DocumentReviseArguments.model_json_schema(),
    source=_SOURCE,
    category="deliverable",
    read_only=False,
)
_SQL_SOURCE_MAP = {
    "type": "object",
    "propertyNames": {"pattern": r"^(?!__cognis_)[A-Za-z_][A-Za-z0-9_]{0,63}$"},
    "additionalProperties": {"type": "string", "minLength": 1},
}
_SQL_SCALAR = {"type": ["string", "number", "boolean", "null"]}
DATA_SQL_TOOL = ToolDefinition(
    name="data_sql",
    description=(
        "Query tabular sources using DuckDB. Map aliases to any artifact revision or lineage "
        "ID (resolved to its current head), or to local paths. Bind $name "
        "parameters as values. INSERT, UPDATE, DELETE, CREATE TABLE, ALTER TABLE ADD COLUMN "
        "and DROP of working tables run as one transaction. On a written DuckDB or SQLite "
        "source, CREATE [OR REPLACE] TABLE|VIEW, DROP TABLE|VIEW and ALTER TABLE "
        "ADD|DROP|RENAME COLUMN or RENAME TO change its schema when named through the alias "
        "(j.items). On a written DuckDB source, a view named cognis_guard that returns rows "
        "with a problem column refuses the batch. Supply commit to publish changed "
        "artifact revisions; expected pins the base for read-modify-write. Rebase tries once. "
        "save_as publishes a new artifact: the result of sql that is one SELECT, a session "
        "table (save_as.table), or else every table the call or session created, as DuckDB. "
        "To create a DuckDB artifact, run CREATE TABLE and INSERT statements with save_as "
        "{format: duckdb}; no sources are needed. In a session, run them first, then call "
        "save_as without sql. open starts an executor "
        "session; session selects it; close discards it. Call with only session and checkpoint=true "
        "to get a read-only DuckDB db_path for python_execute. CSV loads as text and quoting/dialect "
        "may normalize. JSON must be an array of objects; key order and formatting may "
        "normalize. Use DuckDB or Parquet for data written often."
    ),
    parameters={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sql": {
                "anyOf": [
                    {"type": "string", "minLength": 1},
                    {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
                ]
            },
            "sources": _SQL_SOURCE_MAP,
            "params": {
                "type": "object",
                "propertyNames": {"pattern": "^[A-Za-z_][A-Za-z0-9_]*$"},
                "additionalProperties": {
                    "anyOf": [_SQL_SCALAR, {"type": "array", "items": _SQL_SCALAR}]
                },
            },
            "commit": {"type": "string", "pattern": r"\S"},
            "expected": {
                "type": "object",
                "additionalProperties": {"type": "string", "pattern": "^art_[0-9a-f]{32}$"},
            },
            "rebase": {"type": "boolean"},
            "save_as": {
                "type": "object",
                "additionalProperties": False,
                "required": ["format"],
                "properties": {
                    "format": {"enum": ["parquet", "duckdb"]},
                    "table": {"type": "string", "minLength": 1},
                },
            },
            "session": {"type": "string", "minLength": 1},
            "checkpoint": {"type": "boolean"},
            "open": _SQL_SOURCE_MAP,
            "close": {"type": "boolean"},
        },
    },
    source=_SOURCE,
    category="artifact",
    read_only=False,
    max_result_size=50_000,
    timeout_seconds=120,
)
DOCUMENT_CHAT_TOOLS = (
    DOCUMENT_READ_TOOL,
    DOCUMENT_ACTION_RUN_TOOL,
    DOCUMENT_WORK_TOOL,
    DOCUMENT_REVISE_TOOL,
)

# Resume a workflow `wait` step (docs/specs/work-board-v2.md §5). Called by a
# deterministic tool_call step of a task with the same owner and origin.
WORK_RESUME_TOOL = ToolDefinition(
    name="work_resume",
    description=(
        "End a work item's wait with outcome met (continue) or failed (follow the step's "
        "on_error). Name the wait by the key and generation the item's waiting shows. A "
        "repeated call for the same wait returns resumed=false; a wait that no longer "
        "waits on them is stale."
    ),
    parameters={
        "type": "object",
        "additionalProperties": False,
        "required": ["work_id", "key", "generation", "outcome"],
        "properties": {
            "work_id": {"type": "string", "minLength": 1, "description": "task:<task_id>"},
            "key": {"type": "string", "minLength": 1, "maxLength": 128},
            "generation": {"type": "integer", "minimum": 1},
            "outcome": {"enum": ["met", "failed"]},
            "evidence": {
                "type": "array",
                "maxItems": 10,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["label"],
                    "properties": {
                        "label": {"type": "string", "minLength": 1, "maxLength": 200},
                        "url": {"type": "string", "maxLength": 2048},
                        "artifact_id": {"type": "string", "minLength": 1, "maxLength": 128},
                    },
                },
            },
        },
    },
    source=_SOURCE,
    category="orchestration",
    read_only=False,
)

# Start work on a row of the owner's item list (docs/specs/work-board-v2.md §9).
# Called by a deterministic tool_call step of a task the document owner owns; the
# server evaluates the row exactly as `POST /deliverables/{id}/work` does.
WORK_START_TOOL = ToolDefinition(
    name="work_start",
    description=(
        "Start work on one row of a document's item list as its owner would from the "
        "board: the row, its verb and the pipeline are evaluated on the server. Work "
        "already in progress for the row is returned with created=false. A started "
        "item may wait as queued until its agent has a free slot. authorize may name "
        "only stages the pipeline authorizes by default."
    ),
    parameters={
        "type": "object",
        "additionalProperties": False,
        "required": ["document_id", "block_id", "key", "verb"],
        "properties": {
            "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "block_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "key": {"type": "string", "minLength": 1, "maxLength": 512},
            "verb": {"type": "string", "minLength": 1, "maxLength": 64},
            "pipeline": {"type": "string", "minLength": 1, "maxLength": 64},
            "authorize": {
                "type": "array",
                "maxItems": 12,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 64},
            },
            "text": {"type": "string", "maxLength": 4000},
            "agent_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
        },
    },
    source=_SOURCE,
    category="orchestration",
    read_only=False,
)

STEP_COMPLETE_TOOL = ToolDefinition(
    name="step_complete",
    description=(
        "Signal that this workflow step is complete. "
        "Call this when the step objective is satisfied."
    ),
    parameters={
        "type": "object",
        "properties": {
            "summary": {
                "type": "string",
                "minLength": 1,
                "pattern": "\\S",
                "description": "Brief summary of what was accomplished in this step.",
            },
            "outputs": {
                "type": "object",
                "description": "Structured outputs from this step (key-value pairs).",
            },
            "metadata": {
                "type": "object",
                "description": (
                    "Workflow-step-specific structured metadata. When the current step defines "
                    "a metadata contract, all required fields must be present and must match "
                    "the declared JSON types."
                ),
            },
            "claims": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Claims about what was achieved, for evaluation.",
            },
            "outcome": {
                "type": "object",
                "description": (
                    "Optional business outcome for this step. Use status 'rejected' when the "
                    "step completed properly but the reviewed work should go back for revision, "
                    "or 'failed' when the step itself could not complete successfully."
                ),
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["success", "rejected", "failed"],
                        "description": "Outcome status for workflow routing.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Required for rejected or failed outcomes.",
                    },
                },
                "required": ["status"],
            },
            "notification": {
                "type": "object",
                "description": (
                    "Completion delivery choice. Use 'silent' only when silent completion "
                    "is explicitly allowed and nothing user-actionable happened. Use 'direct' for "
                    "ready-to-read outputs like daily briefs or summaries when the result should be "
                    "sent directly to the resolved target channel. When silent completion is "
                    "allowed, omitting this completes silently: set mode 'direct' whenever there "
                    "is something to report."
                ),
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["silent", "direct"],
                        "description": (
                            "Request silent completion with no outward notification, or direct "
                            "delivery to the resolved target channel."
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "description": "Required for silent completion. Optional for direct.",
                    },
                },
                "required": ["mode"],
            },
        },
        "required": ["summary"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

_KEY_VALUE_ITEMS_SCHEMA = {
    "oneOf": [
        {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "key": {"type": "string"},
                    "name": {"type": "string"},
                    "value": {},
                    "tone": {
                        "type": "string",
                        "enum": ["neutral", "positive", "warning", "critical", "info"],
                    },
                },
            },
        },
        {"type": "object"},
    ]
}

_BIND_SCHEMA = Binding.model_json_schema()
_QUERY_SCHEMA = Query.model_json_schema()
_LIVE_CHART_SCHEMA = copy.deepcopy(CANONICAL_CHART_BLOCK_SCHEMA)
_LIVE_CHART_SCHEMA["properties"]["series"] = {
    "oneOf": [_LIVE_CHART_SCHEMA["properties"]["series"], _BIND_SCHEMA, _QUERY_SCHEMA]
}

_ITEM_BLOCKS_SCHEMA = {
    "type": "array",
    "items": {
        "anyOf": [
            {"$ref": "#/definitions/genericRichBlock"},
            {"type": "object", "not": {"required": ["type"]}},
        ]
    },
}

_GENERIC_RICH_BLOCK_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": sorted(SUPPORTED_RICH_BLOCK_TYPES)},
        "variant": {"type": "string"},
        "dek": {"type": "string"},
        # A string, or a step timer's list of pills (its own schema below states the shape).
        "summary": {"type": ["string", "array", "object"]},
        "href": {"type": "string"},
        "run": {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_]{0,47}$"},
        "row_action": RowAction.model_json_schema(),
        "row_actions": inline_schema(ROW_ACTIONS_ADAPTER.json_schema()),
        "content": {"oneOf": [{"type": "string"}, _BIND_SCHEMA]},
        "copy_text": {
            "oneOf": [
                {"type": "string", "maxLength": COPY_TEXT_LIMIT},
                _BIND_SCHEMA,
                _QUERY_SCHEMA,
            ],
            "description": (
                "actions block only: plain text for a Copy button (phones open the share "
                "sheet). A query returns one row with a value column. items is then optional."
            ),
        },
        "sources": {
            "oneOf": [
                {"type": "string", "minLength": 1},
                {
                    "type": "array",
                    "items": {
                        "anyOf": [
                            {"type": "string", "minLength": 1},
                            {"type": "object"},
                        ]
                    },
                },
            ],
            "description": (
                "Optional source records or document-level source IDs. For source_list, "
                "omit this field to render every document-level source."
            ),
        },
        "source_ids": {
            "oneOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string", "minLength": 1}},
            ]
        },
        "citations": {
            "oneOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string", "minLength": 1}},
            ]
        },
        "icon": {"type": ["string", "number", "integer", "boolean", "null"]},
        "tone": {
            "type": "string",
            "description": (
                "Semantic tone. On metric: positive, warning, critical, info or neutral; "
                "a bound/query metric value row may also carry a tone column."
            ),
        },
        "unit": {
            "type": "string",
            "description": (
                "metric: unit ID or custom notation (see rich_value_format) used to format a "
                "numeric value; other text is shown as a suffix label."
            ),
        },
        "decimals": RICH_DECIMALS_SCHEMA,
        "number_format": {
            **RICH_NUMBER_FORMAT_SCHEMA,
            "description": "chart, metric, table and data_table override of the document number_format.",
        },
        "media": RICH_MEDIA_INPUT_SCHEMA,
        "blocks": {
            "type": "array",
            "items": {"$ref": "#/definitions/genericRichBlock"},
        },
        "children": {
            "type": "array",
            "items": {"$ref": "#/definitions/genericRichBlock"},
        },
    },
    "required": ["type"],
    "if": {"properties": {"type": {"const": "chart"}}, "required": ["type"]},
    "then": _LIVE_CHART_SCHEMA,
    "allOf": [
        {
            "if": {"properties": {"type": {"const": "product_comparison"}}, "required": ["type"]},
            "then": PRODUCT_COMPARISON_BLOCK_SCHEMA,
        },
        {
            "if": {"properties": {"type": {"const": "custom"}}, "required": ["type"]},
            "then": inline_schema(CustomBlock.model_json_schema()),
        },
        *(
            {
                "if": {"properties": {"type": {"const": name}}, "required": ["type"]},
                "then": inline_schema(model.model_json_schema()),
            }
            for name, model in (
                ("map", MapBlock),
                ("calendar", CalendarBlock),
                ("video", VideoBlock),
                ("step_timer", StepTimerBlock),
                ("action_history", ActionHistoryBlock),
                ("proposal", ProposalBlock),
                ("work_list", WorkListBlock),
                ("item_filter", ItemFilterBlock),
                ("quiz", QuizBlock),
                ("model", NativeBlock),
                ("family_tree", FamilyTreeBlock),
                ("person_profile", PersonProfileBlock),
                ("person_grid", PersonGridBlock),
                ("photo_grid", PhotoGridBlock),
            )
        ),
        {
            "if": {"properties": {"type": {"const": "metric"}}, "required": ["type"]},
            "then": {"properties": METRIC_STAT_PROPERTIES_SCHEMA},
        },
        {
            "if": {"properties": {"type": {"const": "hero"}}, "required": ["type"]},
            "then": {
                "properties": {
                    "badges": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "oneOf": [
                                {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 80,
                                    "pattern": "\\S",
                                },
                                {
                                    "type": "object",
                                    "properties": {
                                        "label": {
                                            "type": "string",
                                            "minLength": 1,
                                            "maxLength": 80,
                                            "pattern": "\\S",
                                        },
                                        "tone": {
                                            "type": "string",
                                            "enum": [
                                                "neutral",
                                                "info",
                                                "success",
                                                "warning",
                                                "danger",
                                            ],
                                        },
                                    },
                                    "required": ["label"],
                                    "additionalProperties": False,
                                },
                            ]
                        },
                    },
                    "tags": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "oneOf": [
                                {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 80,
                                    "pattern": "\\S",
                                },
                                {
                                    "type": "object",
                                    "properties": {
                                        "label": {
                                            "type": "string",
                                            "minLength": 1,
                                            "maxLength": 80,
                                            "pattern": "\\S",
                                        },
                                        "tone": {
                                            "type": "string",
                                            "enum": [
                                                "neutral",
                                                "info",
                                                "success",
                                                "warning",
                                                "danger",
                                            ],
                                        },
                                    },
                                    "required": ["label"],
                                    "additionalProperties": False,
                                },
                            ]
                        },
                    },
                }
            },
        },
        {
            "if": {
                "properties": {"type": {"enum": ["kv", "key_value"]}},
                "required": ["type"],
            },
            "then": {
                "properties": {
                    "variant": {"type": "string", "enum": ["summary"]},
                    "items": {
                        "oneOf": [
                            copy.deepcopy(_KEY_VALUE_ITEMS_SCHEMA),
                            _BIND_SCHEMA,
                            _QUERY_SCHEMA,
                        ]
                    },
                    "data": copy.deepcopy(_KEY_VALUE_ITEMS_SCHEMA),
                    "steps": copy.deepcopy(_KEY_VALUE_ITEMS_SCHEMA),
                },
                "not": {
                    "anyOf": [
                        {"required": ["columns"]},
                        {"required": ["width"]},
                        {"required": ["widths"]},
                        {"required": ["items", "data"]},
                        {"required": ["items", "steps"]},
                        {"required": ["data", "steps"]},
                    ],
                },
            },
        },
        {
            "if": {"properties": {"type": {"const": "markdown"}}, "required": ["type"]},
            "then": {
                "properties": {
                    "content": {
                        "oneOf": [
                            {"type": "string", "minLength": 1, "pattern": "\\S"},
                            _BIND_SCHEMA,
                        ]
                    }
                },
                "required": ["content"],
            },
        },
        {
            "if": {"properties": {"type": {"const": "mermaid"}}, "required": ["type"]},
            "then": {
                "properties": {
                    "source": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": "\\S",
                        "description": "Canonical Mermaid diagram source.",
                    },
                    "code": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": "\\S",
                        "description": "Accepted alias for Mermaid source; prefer source.",
                    },
                    "content": {"type": "string", "minLength": 1, "pattern": "\\S"},
                },
                "anyOf": [
                    {"required": ["source"]},
                    {"required": ["code"]},
                    {"required": ["content"]},
                ],
            },
        },
        {
            "if": {"properties": {"type": {"enum": ["accordion", "modal", "tabs"]}}},
            "then": {"properties": {"items": _ITEM_BLOCKS_SCHEMA}},
        },
        {
            "if": {"properties": {"type": {"const": "gallery"}}, "required": ["type"]},
            "then": {
                "anyOf": [
                    {"properties": {"items": _ITEM_BLOCKS_SCHEMA}},
                    inline_schema(GalleryQueryBlock.model_json_schema()),
                ]
            },
        },
    ],
    "additionalProperties": True,
}

_PAYLOAD_ARTIFACT_SCHEMA = {
    "type": "object",
    "properties": {
        "artifact_id": {
            "type": "string",
            "pattern": "^art_[0-9a-f]{32}$",
            "description": (
                "Immutable application/json artifact produced by artifact_publish. "
                "Prefer this source for substantial payloads: create an editable local JSON "
                "file with the available file-editing tool, publish it as application/json, "
                "then validate and write using the returned art_ ID. "
                "Local paths, URLs, content refs, base64, and artifact value refs are not accepted."
            ),
        }
    },
    "required": ["artifact_id"],
    "additionalProperties": False,
}

_SUPERSEDES_SCHEMA = {
    "type": "string",
    "pattern": "^dlv_[0-9a-f]{32}$",
    "description": (
        "Optional dlv_ ID of the latest revision of an existing deliverable that this "
        "write replaces. The new deliverable becomes the next revision of the same "
        "document; older revisions stay readable in its revision history. Requires "
        "lineage write access (owner, project assignment or explicit grant). A moved "
        "head is rejected, including in the same session or workflow step; re-read "
        "and decide before another write. Omit to "
        "create an independent deliverable."
    ),
}

_PROJECT_ID_SCHEMA = {
    "type": "string",
    "description": (
        "Optional project for a new document created outside project work. Deliverables "
        "written in shared project chats or tasks join that project automatically, and "
        "revisions keep the project of the document they supersede."
    ),
}

_TEXT_WRITE_DELIVERABLE_SCHEMA = {
    "type": "object",
    "properties": {
        "content": {
            "type": "string",
            "minLength": 1,
            "pattern": "\\S",
            "description": (
                "Required fallback deliverable content. In workflow/task steps "
                "this is the durable step output fallback; in direct chat it is "
                "the fallback for a shareable artifact. Do not use for "
                "intermediate progress or unvalidated drafts."
            ),
        },
        "format": {
            "type": "string",
            "enum": ["markdown", "plain", "html"],
            "description": "How the deliverable should be rendered.",
            "default": "markdown",
        },
        "title": {
            "type": "string",
            "description": "Optional title for the deliverable.",
        },
        "outputs": {
            "type": "object",
            "description": "Optional structured sidecar data for evaluators or later steps.",
        },
        "supersedes": _SUPERSEDES_SCHEMA,
        "project_id": _PROJECT_ID_SCHEMA,
    },
    "required": ["content"],
    "additionalProperties": False,
}

_GENERIC_RICH_PAYLOAD_SCHEMA = {
    "type": "object",
    "definitions": {"genericRichBlock": _GENERIC_RICH_BLOCK_SCHEMA},
    "properties": {
        "type": {"type": "string", "enum": ["report", "dashboard", "pulse", "explainer"]},
        "audience": {"type": "string", "enum": list(LEVELS)},
        "title": {"type": "string", "minLength": 1, "pattern": "\\S"},
        "blocks": {
            "type": "array",
            "items": _GENERIC_RICH_BLOCK_SCHEMA,
        },
        "pages": rich_pages_input_schema(_GENERIC_RICH_BLOCK_SCHEMA),
        "follow_ups": RICH_FOLLOW_UPS_SCHEMA,
        "assets": {"type": "array", "items": {"type": "object"}},
        "sources": {"type": "array", "items": {"type": "object"}},
        "actions": inline_schema(ACTION_ADAPTER.json_schema()),
        "chat": inline_schema(ChatDeclaration.model_json_schema()),
        "shortcuts": {
            **inline_schema(SHORTCUTS_ADAPTER.json_schema()),
            "description": (
                "Keyboard shortcuts of the app: one printable key each, bound to one of run "
                "(a declared action), slot (an item slot, on the focused row), page or param+value. "
                "Standard/Vim keys need override: true; modifiers, Enter, Esc, Tab, Space, ? are reserved."
            ),
        },
        "data_sources": {
            "type": "object",
            "maxProperties": 16,
            "propertyNames": {"pattern": "^[A-Za-z][A-Za-z0-9_]{0,47}$"},
            "additionalProperties": DataSource.model_json_schema(),
        },
        "params": {
            "type": "object",
            "maxProperties": 24,
            "propertyNames": {"pattern": "^[A-Za-z][A-Za-z0-9_]{0,47}$"},
            "additionalProperties": inline_schema(PARAMETER_ADAPTER.json_schema()),
        },
        "timezone": {"type": "string", "maxLength": 64},
        "language": {
            "type": "string",
            "enum": ["cs", "en"],
            "description": "Language of labels the viewer writes into genealogy blocks; default browser.",
        },
        "chart_colors": {
            **CHART_COLORS_SCHEMA,
            "description": "Document-wide chart colours by series or donut category name; "
            "a chart's own series_colors overrides them. Unpinned series get a consistent "
            "theme colour across every chart automatically. " + CHART_COLORS_SCHEMA["description"],
        },
        "number_format": {
            **RICH_NUMBER_FORMAT_SCHEMA,
            "description": (
                "Document number locale and optional grouping override, for example "
                '{"locale": "cs-CZ", "grouping": "."}.'
            ),
        },
        "datasets": {"type": "array", "items": {"type": "object"}},
        "exports": {"type": "array", "items": {"type": "object"}},
        "outputs": {"type": "object"},
        "metadata": {
            "type": "object",
            "properties": {
                "presentation": {"type": "string", "enum": ["dashboard", "pulse", "explainer"]},
                "viewer_identity": {
                    "oneOf": [
                        {"type": "null"},
                        {
                            "type": "object",
                            "properties": {
                                "label": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 64,
                                    "pattern": "\\S",
                                },
                                "accent": VIEWER_ACCENT_SCHEMA,
                                "header": VIEWER_HEADER_SCHEMA,
                                "icon": {
                                    "type": "object",
                                    "description": (
                                        "Document icon shown in the Library, chat, viewer and "
                                        "browser tab: an icon-set name, or ref to an image "
                                        "artifact (PNG, JPEG, WebP or SVG) with alt. A revision "
                                        "may reuse the previous icon by its media key."
                                    ),
                                    "properties": {
                                        "ref": {
                                            "type": "string",
                                            "minLength": 1,
                                            "maxLength": 128,
                                            "description": "Image ref: art_... or a generated img_...",
                                        },
                                        "key": {
                                            "type": "string",
                                            "pattern": "^media_[0-9a-f]{24}$",
                                        },
                                        "name": {
                                            "type": "string",
                                            "enum": [
                                                "activity",
                                                "alert",
                                                "arrow_up_right",
                                                "calendar",
                                                "check",
                                                "clock",
                                                "external",
                                                "info",
                                                "trend_down",
                                                "trend_up",
                                            ],
                                        },
                                        "alt": {
                                            "type": "string",
                                            "minLength": 1,
                                            "maxLength": 64,
                                            "pattern": "\\S",
                                        },
                                    },
                                    # Exactly one source; an image always needs alt.
                                    "oneOf": [
                                        {
                                            "required": ["name"],
                                            "not": {
                                                "anyOf": [
                                                    {"required": ["ref"]},
                                                    {"required": ["key"]},
                                                ]
                                            },
                                        },
                                        {
                                            "required": ["ref", "alt"],
                                            "not": {
                                                "anyOf": [
                                                    {"required": ["name"]},
                                                    {"required": ["key"]},
                                                ]
                                            },
                                        },
                                        {
                                            "required": ["key", "alt"],
                                            "not": {
                                                "anyOf": [
                                                    {"required": ["name"]},
                                                    {"required": ["ref"]},
                                                ]
                                            },
                                        },
                                    ],
                                    "additionalProperties": False,
                                },
                            },
                            "anyOf": [
                                {"required": ["label"]},
                                {"required": ["icon"]},
                                {"required": ["accent"]},
                            ],
                            "allOf": [
                                {
                                    "if": {"not": {"required": ["label"]}},
                                    "then": {"properties": {"icon": {"required": ["alt"]}}},
                                }
                            ],
                            "additionalProperties": False,
                        },
                    ]
                },
            },
        },
    },
    "required": ["title"],
    "oneOf": [{"required": ["blocks"]}, {"required": ["pages"]}],
    "allOf": [
        {
            "if": {"required": ["type"], "properties": {"type": {"const": "pulse"}}},
            "else": {
                "properties": {"metadata": {"properties": {"presentation": {"const": "dashboard"}}}}
            },
        }
    ],
    "additionalProperties": True,
}

_RICH_WRITE_DELIVERABLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "definitions": {"genericRichBlock": _GENERIC_RICH_BLOCK_SCHEMA},
    "properties": {
        "action": {"type": "string", "const": "rich"},
        "payload": _GENERIC_RICH_PAYLOAD_SCHEMA,
        "payload_artifact": _PAYLOAD_ARTIFACT_SCHEMA,
        "supersedes": _SUPERSEDES_SCHEMA,
        "project_id": _PROJECT_ID_SCHEMA,
    },
    "required": ["action"],
    "oneOf": [{"required": ["payload"]}, {"required": ["payload_artifact"]}],
    "additionalProperties": False,
}

_DASHBOARD_AUTHORING_SCHEMA: dict[str, Any] = copy.deepcopy(_RICH_WRITE_DELIVERABLE_SCHEMA)
_DASHBOARD_AUTHORING_SCHEMA["properties"]["action"]["const"] = "rich:dashboard"
_EXPLAINER_SCHEMA: dict[str, Any] = copy.deepcopy(_RICH_WRITE_DELIVERABLE_SCHEMA)
_EXPLAINER_SCHEMA["properties"]["action"]["const"] = "rich:explainer"
_lesson = _EXPLAINER_SCHEMA["properties"]["payload"]
_lesson["description"] = DESCRIPTOR["summary"]
_lesson["properties"]["type"] = {"const": "explainer"}
_lesson["required"] = ["audience", "language", "title", "blocks", "sources"]

_PULSE_WRITE_DELIVERABLE_SCHEMA = copy.deepcopy(PULSE_WRITE_DELIVERABLE_SCHEMA)
_PULSE_BLOCK_SCHEMA = _PULSE_WRITE_DELIVERABLE_SCHEMA["definitions"]["pulseRichBlock"]
_PULSE_PAYLOAD_SCHEMA = _PULSE_WRITE_DELIVERABLE_SCHEMA["properties"]["rich"]
_PULSE_PAYLOAD_SCHEMA["properties"]["title"] = {
    "type": "string",
    "minLength": 1,
    "pattern": "\\S",
}
_PULSE_PAYLOAD_SCHEMA["required"] = [
    "title",
    *[field for field in _PULSE_PAYLOAD_SCHEMA.get("required", []) if field != "title"],
]
_PULSE_METADATA_SCHEMA = _PULSE_PAYLOAD_SCHEMA["properties"]["metadata"]
_PULSE_METADATA_SCHEMA["properties"]["presentation"] = {"type": "string", "const": "pulse"}
_PULSE_PAYLOAD_SCHEMA["properties"]["type"] = {"type": "string", "const": "pulse"}
_PULSE_METADATA_SCHEMA["required"] = [
    field for field in _PULSE_METADATA_SCHEMA.get("required", []) if field != "presentation"
]
_PULSE_AUTHORING_SCHEMA = {
    "type": "object",
    "definitions": {"pulseRichBlock": _PULSE_BLOCK_SCHEMA},
    "properties": {
        "action": {"type": "string", "const": "rich:pulse"},
        "payload": _PULSE_PAYLOAD_SCHEMA,
        "payload_artifact": _PAYLOAD_ARTIFACT_SCHEMA,
        "supersedes": _SUPERSEDES_SCHEMA,
        "project_id": _PROJECT_ID_SCHEMA,
    },
    "required": ["action"],
    "oneOf": [{"required": ["payload"]}, {"required": ["payload_artifact"]}],
    "additionalProperties": False,
}

_RICH_TABLE_LAYOUT_CONTRACT: dict[str, object] = {
    "summary": (
        "table and data_table size columns to their content: short values and headers "
        "stay on one line at full width and the table scrolls sideways instead of "
        "truncating. Only free text (40+ characters with spaces) may narrow: data_table "
        "clips it with the full text on hover and in the expanded row (unless "
        "detail_columns leaves the column out), table wraps it."
    ),
    "fields": {
        "columns[].wrap": (
            "true wraps the column over lines (up to max_width, default 40 characters); "
            "false keeps it on one line at full width and wins over max_width. Omit to "
            "decide from the content."
        ),
        "columns[].max_width": (
            "widest the column grows, in characters (8-120); numbers keep their full width."
        ),
        "freeze_first_column": (
            "default true: the first column stays in view while the table scrolls "
            "sideways, unless it is wider than half the width the pinned row actions "
            "leave. false disables it."
        ),
        "sticky_header": (
            "data_table default true (header stays visible in its scroll area); table "
            "default false, true gives the table its own scroll area with a sticky header."
        ),
        "row actions": "the row-actions column stays pinned to the right edge.",
        "layout": (
            "data_table only: table (default), cards or list. cards shows each row as a "
            "picture card (the image column as a cover, title and subtitle, a status badge, "
            "up to 3 fact chips, row_actions as buttons); list shows to-do-like rows (a tone "
            "icon, title and detail, a trailing date or value). A data_table with an image "
            "column shows cards on phones unless layout is table. Things you own get "
            "pictures, things you do get list rows, things you compare get tables. items "
            "(needs row_key and item) makes each row an actionable item the reader handles "
            "in place; see item."
        ),
        "item": (
            "data_table layout items only: {title_column, kind_column?, kinds? {value: {label, "
            "icon?, hue?}}, due_column? (ISO date or datetime), source? {label_column, "
            "url_column?, kind_column?}, work_column? (work item IDs), muted_column? (true dims "
            "a row whose facts may be stale), detail? {columns?, "
            "notes_column?, history_column? ([{at, actor, text}]), param? (a transient text "
            "param set to the open item's key), sections? (up to 6 data blocks evaluated with "
            "param), page? (a page id opened with param)}, capture? {run, text_input, "
            "when_input?, kind_input?, placeholder?}, and gesture slots done, snooze, edit, "
            "decide, delegate, ask, open, drop: {run, label?, inputs? {action_input: column}, "
            "when? {column, equals|in}}}. snooze adds until_input (a datetime input) and "
            "presets (hour, evening, morning, next_week, pick) with morning/evening 'HH:MM' or "
            "{param}; decide adds choice_input and options_column. Phones swipe right for done "
            "and left for snooze; keys j/k x s e a d Enter n z. Give the done/snooze/drop "
            "actions optimistic {hide: true} and undo {run, inputs_from: 'result'}; their "
            "workflow returns outputs.undo with the inverse's inputs. Pair with an "
            "action_history block {limit?, actions?} so the reader sees and undoes what they did."
        ),
        "title_column, subtitle_column, status_column, tone_column, trailing_column": (
            "keys of declared columns for cards and list. Omitted: the first priority 1 "
            "columns (not the image) become title and subtitle; status_column defaults to "
            "a column keyed status; the tone of the badge or icon comes from the row field "
            "tone (or tone_column); trailing_column defaults to the next column."
        ),
        "chip_columns": "1-3 keys of declared columns shown as label and value chips on a card.",
        "size_column": (
            "layout news only: key of a declared column whose value sizes each story card: "
            "hero (full width, large image, big headline), large (standard card with image) "
            "or compact (one headline line with a small thumbnail or the outlet's initial). "
            "Other values show a standard card. Rows read title, consequence, url, outlet, "
            "topic, published_at and the image column. Set, the first-row-wide and preview "
            "rules do not apply."
        ),
        "list rows: expandable, icon_column, color_column, icon_label_column": (
            "layout list only. expandable true shows a row as its text (wrapped, with the "
            "status as one quiet marker) and opens the rest on tap: facts, long text, the "
            "row_actions as labelled buttons. icon_column, color_column and icon_label_column "
            "name row fields: an icon name, a hue token and the text naming the icon."
        ),
        "heading: icon, color, count, hide_when_empty": (
            "data_table title extras: icon (icon name), color (hue token), count true shows "
            "the number of rows, hide_when_empty true shows nothing, not the empty state, "
            "when there are no rows (one list per kind)."
        ),
        "empty": (
            "data_table and grid/columns/card_grid/dashboard: {title?, body?, run?} shown "
            "instead of an empty block, with an optional button for the declared action run."
        ),
        "callout variant focus": (
            "callout with variant focus is the single 'what needs me' moment: an icon (icon, "
            "tone), the title, one line of content and, with run naming a declared action, "
            "one button."
        ),
    },
}

_RICH_VALUE_FORMAT_CONTRACT: dict[str, object] = {
    "summary": (
        "Send raw numbers and declare a unit; the renderer formats them everywhere: "
        "chart axes (compact, e.g. 9,3 mil. Kč), chart tooltips, chart data table and "
        "donut legend (full value, donut/pie with percentage share), metric values and "
        "table/data_table numeric cells and footers. Text values are shown unchanged."
    ),
    "fields": {
        "number_format": (
            "Payload level and per chart/metric/table/data_table block: {locale?: BCP 47, "
            "grouping?: separator}. Separators come from the locale (viewer locale when "
            "omitted); grouping overrides the thousands separator, '' disables it."
        ),
        "chart": (
            "y_axis.unit and y_axis.decimals for all series (also query/bind series); "
            "series[].unit and series[].decimals per literal series. A y_axis.unit that is "
            "not a unit ID stays a plain suffix label."
        ),
        "metric": (
            "unit, decimals; used when the value (literal or bound) is a number. A unit "
            "that is not a unit ID stays a plain suffix label. tone (literal, bound, or a "
            "tone column next to value in the value query row) colours the card. A numeric "
            "delta with delta_unit (percent or value) renders with arrow, sign and "
            "delta_polarity colour; delta_decimals sets its decimals."
        ),
        "table_columns": (
            "columns[].unit, columns[].decimals, columns[].footer (sum, avg, min, max, "
            "count over all filtered rows, numeric cells only)."
        ),
    },
    "custom_units": {
        "prefix:<text>": "text before the number",
        "suffix:<text>": "text after the number, e.g. suffix:Kč/m²",
        "si:<prefix><unit>": "SI scaling, e.g. si:kW for values in kW",
        "count:<unit>": "count with compact axis form",
        "currency:<ISO code or symbol>": "ISO codes use locale currency formatting",
        "currency:financial:<symbol>[:suffix]": "symbol never abbreviated",
        "time:<format>": "epoch milliseconds as YYYY-MM-DD HH:mm:ss style pattern",
        "bool:<true>/<false>": "text for true/non-zero and false/zero",
    },
    "units": {
        category: [unit_id for unit_id, _spec in units] for category, units in UNIT_CATEGORIES
    },
    "currency_codes": "currency<ISO 4217 code> accepts any ISO code, e.g. currencyHUF.",
}

_WRITE_DELIVERABLE_DESCRIPTION = (
    "For Rich or complex content, draft first, then publish. "
    "Write a durable deliverable after the work is complete. In a workflow step the "
    "deliverable is the step's durable output (evaluator input, downstream input, "
    "handoff, or final delivery): write it after validation or review and before "
    "step_complete; repeated calls revise that step output. Deliverables belong to the "
    "owning agent; other agents need explicit sharing, knowledgebase access, or a "
    "delegated-work entitlement. Each direct-chat call creates an independent output, "
    "presented at turn completion. To revise an existing deliverable, pass its latest "
    "dlv_ ID as supersedes; older revisions stay in its history. For data-backed "
    "dashboards and analytics, update the bound artifact for routine data changes, "
    "not the deliverable; follow its latest revision without pinned. Revise the "
    "document for deliberate design changes only. See the Rich skill's Live data "
    "dashboard recipe; one-off reports and frozen snapshots remain whole documents. "
    "Rich authoring uses "
    "exactly one payload or payload_artifact source, and Cognis derives the Markdown "
    "fallback. For a large Rich payload, create a local JSON file and publish it "
    "as application/json with artifact_publish, then use payload_artifact. "
    "Optionally preflight with validate_tool_call; if preflighted, write the "
    "exact unchanged arguments. Create private drafts with artifact_write or artifact_publish, "
    "draft=true and application/vnd.cognis.rich+json. Edit the drf_ ID, read errors "
    "and hints, inspect artifact_read(rendered=true), then publish=true once. "
    "Never publish just to preview. Attach only the returned real document ID. "
    "Set payload.type to report, dashboard or pulse. "
    "Use composition_hints as advisory feedback. Compose for a reader: one "
    "clear focal point, prose in markdown or section blocks, charts only for multi-point "
    "quantitative series, and no nested cards or walls of same-weight tiles."
)

_RICH_SIZE_LIMITS: dict[str, object] = {
    "blocks_per_page": RICH_PAGE_MAX_BLOCKS,
    "blocks_per_document": RICH_DELIVERABLE_MAX_BLOCKS,
    "sql_queries_per_page": RICH_PAGE_MAX_QUERIES,
    "sql_queries_per_document": RICH_DELIVERABLE_MAX_QUERIES,
    "block_nesting_depth": RICH_BLOCK_MAX_DEPTH,
    "payload_bytes": RICH_DELIVERABLE_MAX_BYTES,
    "pages": "2-8",
    "notes": (
        "Block and query counts include nested blocks; a document without pages is one "
        "page. payload_bytes is compact UTF-8 JSON for inline payloads and the file as "
        "given for payload_artifact and drafts. One tool call carries at most 256,000 "
        "characters of arguments: publish a larger payload as a JSON file for "
        "payload_artifact or build it in a draft. Viewers evaluate only the shown page; "
        "exports, previews and document chat evaluate the whole document."
    ),
}

_GENERIC_RICH_COMPOSITION_GUIDE: dict[str, object] = {
    "principle": (
        "Generic rich deliverables are use-case-neutral: there is no preset for "
        "most archetypes. Compose the block vocabulary the way a human editor "
        "or designer would for that specific reader and content, not by "
        "reflexively wrapping every fact in a card. One clear focal point per "
        "deliverable; hierarchy over uniform tiles; prose stays prose. Use "
        "meaningful rich elements rather than only Markdown: verified, "
        "subject-specific images for recognition or comparison and diagrams "
        "for relationships or processes when useful. Keep media with its item, "
        "with alt text and provenance; never invent URLs or use unrelated "
        "decoration. Do not force visuals or charts that add no value."
    ),
    "block_families": {
        "status_at_a_glance": {
            "blocks": ["dashboard", "metric", "status", "status_grid", "card_grid"],
            "use_for": "Numeric or state summaries meant to be scanned in seconds.",
            "avoid": "Do not use for narrative content or a single number with no comparison.",
        },
        "narrative_with_evidence": {
            "blocks": ["research_answer", "evidence_report", "claim_cards", "quote"],
            "use_for": (
                "Answers, findings, or claims that must show supporting sources; "
                "research_answer for a direct answer with key points and "
                "citations, evidence_report/claim_cards for multiple weighed "
                "claims each with its own evidence and confidence."
            ),
        },
        "comparison_and_decision": {
            "blocks": ["comparison_matrix", "decision_matrix", "table"],
            "use_for": "Options being weighed against each other on shared criteria.",
        },
        "sequence_and_process": {
            "blocks": [
                "timeline",
                "steps",
                "step_timer",
                "quiz",
                "model",
                "day_agenda",
                "incident_timeline",
                "checklist",
            ],
            "use_for": (
                "Anything with an inherent order: events, procedures, agendas, incident "
                "chronology. step_timer is a guided timer for timed steps such as brewing, "
                "cooking or workouts: steps [{at (seconds), label, sub, target, end}] or "
                "{bind}/{query} rows, optional target_unit, summary pills and a "
                "scale {base, value} (or {bind} yielding it) that scales targets and amounts "
                "in text but never times."
            ),
        },
        "living_apps": {
            "blocks": ["data_table", "item_filter", "action_history", "proposal", "work_list"],
            "use_for": (
                "Things the reader does or handles (tasks, requests, reminders, decisions): a "
                "data_table with layout items and an item declaration whose gestures run "
                "declared actions, optimistically and with undo; action_history lists what the "
                "reader did here with Undo while the item is unchanged. proposal lists "
                "suggested actions from rows {n, title, proposal_id (same on every row), group?, "
                "meta?, mode auto|ask, selected?, result? pending|done|failed|waiting, reason?} "
                "with a toggle each; one Apply runs the declared apply action with inputs "
                "{proposal_id (text), selected (multiple enum of integer n)}, dismiss? runs one with "
                "{proposal_id}. work_list {limit?, filter? {agent}} shows the owner the live "
                "work this document or its app started, grouped by state. item_filter {facets: "
                "[{column, label, values? [{value, label}]}], search_columns, lists?} at the top "
                "of a page filters and searches its item lists in the browser, without queries."
            ),
        },
        "prose_and_structure": {
            "blocks": ["markdown", "section", "stack", "columns", "grid", "hero"],
            "use_for": (
                "Real paragraphs, long-form reading, and layout grouping. Prefer "
                "markdown/section over card for reflective or explanatory prose. "
                "hero accepts an optional media reference (the same media object "
                "shape as figure/card, authorized via ref/artifact_id/content_ref) "
                "as a full-bleed lead banner behind the title/subtitle -- use this "
                "when the deliverable already has a generated banner/cover image "
                "(e.g. for a published article or newsroom piece) so the report "
                "opens with that image instead of a plain gradient hero."
            ),
        },
        "visual_evidence": {
            "blocks": ["chart", "figure", "gallery", "video", "mermaid"],
            "use_for": (
                "chart only for genuinely multi-point quantitative series with a "
                "source and timestamp; figure/gallery for images with alt text "
                "and provenance; video for an embedded YouTube or Vimeo player "
                "(`video`: ID or URL, or {bind} to follow a param; optional title, "
                "caption, start, aspect_ratio, media thumbnail for exports); "
                "mermaid for diagrams."
            ),
        },
        "reference_and_code": {
            "blocks": ["code", "kv", "key_value", "source_list", "link", "link_preview"],
            "use_for": "Code samples, key-value reference data, and source attribution.",
        },
        "emphasis_sparingly": {
            "blocks": ["callout", "divider", "action"],
            "use_for": (
                "callout for exactly one true highlight per deliverable, not "
                "every fact; action for a single explicit next step, not a menu "
                "of buttons; divider to separate real sections, not decoration."
            ),
        },
        "containers": {
            "blocks": ["tabs", "accordion", "modal"],
            "use_for": "Progressive disclosure when there is genuinely more than one story/detail to browse.",
        },
    },
    "archetype_recipes": {
        "rca_or_incident_dashboard": (
            "hero/title -> dashboard or status_grid for current impact -> "
            "incident_timeline for chronology -> evidence_report or "
            "research_answer for root cause -> table for affected systems -> "
            "checklist for remediation actions."
        ),
        "research_answer_or_deep_dive": (
            "research_answer for the direct answer with key_points and "
            "citations -> evidence_report/claim_cards for supporting claims -> "
            "comparison_matrix if alternatives were weighed -> source_list."
        ),
        "newsletter_or_digest": (
            "hero -> card_grid or accordion of story cards (each cited) -> "
            "closing callout -> source_list. Use progressive disclosure "
            "(accordion/tabs) once there is more than a few stories."
        ),
        "product_or_option_comparison": (
            "hero/markdown framing the decision -> a cited comparison_matrix "
            "or decision_matrix as the centerpiece, with exactly one "
            "recommended: true row when recommending an option -> callout "
            "for the recommendation -> research_answer for reasoning. When "
            "individual product imagery or detail is useful, follow the "
            "matrix immediately with a card_grid containing one card per "
            "compared product; repeat the exact product name from its matrix "
            "row, include verified media and source links, and summarize only "
            "product-specific trade-offs. Do not emit a detached image-only "
            "gallery that forces the reader to map pictures back to rows."
        ),
        "scientific_or_technical_report": (
            "markdown/section for abstract and prose -> figure for diagrams "
            "with captions -> table for data -> evidence_report for claims -> "
            "source_list for references. Favor real paragraphs over cards."
        ),
        "architecture_or_design_deck": (
            "hero -> section per concern with markdown prose -> mermaid or "
            "figure per diagram -> table for tradeoffs -> decision_matrix if "
            "choosing between designs."
        ),
        "notes_or_freeform_visualization": (
            "Let the content shape the layout: markdown/section for prose, "
            "timeline/steps only if there is a real sequence, metric/dashboard "
            "only if there are real numbers to scan. Do not force structure "
            "that is not in the content."
        ),
        "operational_dashboard": (
            "Use the registered rich:dashboard operation for an operational "
            "or capacity dashboard. It applies the strict native dashboard "
            "composition contract over generic Rich primitives."
        ),
        "daily_pulse_or_briefing": (
            "Use the registered rich:pulse operation instead of generic rich "
            "for this specific archetype; it is an optional preset, not a "
            "quality requirement for anything else."
        ),
    },
    "anti_patterns": [
        "widget_salad: many small unrelated card/metric/status tiles with no "
        "hierarchy or grouping, forcing the reader to scan everything equally.",
        "nested_cards: a card block containing another card block for no "
        "structural reason; prefer a single card or a section/grid of siblings.",
        "two_point_chart: a chart block with only one or two data points or a "
        "single category; use metric, status, or a sentence instead.",
        "thesis_as_status_pill: compressing a substantive claim or finding "
        "into a status/metric label instead of a paragraph or research_answer.",
        "everything_is_a_card: wrapping plain narrative prose in card/callout "
        "blocks purely to look 'rich'; use markdown/section for prose.",
        "chart_without_provenance: a chart with no source or observed_at.",
    ],
}

WRITE_DELIVERABLE_TOOL = BaseToolDefinition(
    name="write_deliverable",
    description=_WRITE_DELIVERABLE_DESCRIPTION,
    parameters={},
    provider_exposure_schema={
        "type": "object",
        "properties": {
            "content": {"type": "string", "minLength": 1},
            "format": {
                "type": "string",
                "enum": ["markdown", "plain", "html"],
                "default": "markdown",
            },
            "title": {"type": "string"},
            "outputs": {"type": "object"},
            "action": {
                "type": "string",
                "enum": ["rich", "rich:dashboard", "rich:pulse", "rich:explainer"],
            },
            "payload": {
                "type": "object",
                "description": (
                    "Inline Rich payload. Call describe_tool for the selected action's "
                    "authoritative contract."
                ),
            },
            "payload_artifact": _PAYLOAD_ARTIFACT_SCHEMA,
            "supersedes": _SUPERSEDES_SCHEMA,
            "project_id": _PROJECT_ID_SCHEMA,
            "allow_comments": {
                "type": "boolean",
                "default": False,
                "description": "Also create a public, revocable exact-revision guest-comment link. Returned as comment_url; never grants agent dispatch. A link failure preserves the deliverable and must not trigger republication.",
            },
        },
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="deliverable",
    read_only=False,
    non_bypassable=True,
    descriptor_extensions={
        "presentation_contracts": {
            "rich:dashboard": DASHBOARD_PRESENTATION_DESCRIPTOR,
            "rich:pulse": PULSE_PRESENTATION_DESCRIPTOR,
            "rich:explainer": DESCRIPTOR,
        },
        "rich_media_contract": {
            "input": RICH_MEDIA_INPUT_SCHEMA,
            "persisted_reference": {"type": "object", "required": ["key"]},
            "serving": (
                "Media is authorized and validated before persistence, stored by "
                "deliverable-local key without signed URLs, and served only through "
                "authenticated or same-token deliverable media endpoints."
            ),
        },
        "composition_guide": _GENERIC_RICH_COMPOSITION_GUIDE,
        "rich_value_format": _RICH_VALUE_FORMAT_CONTRACT,
        "rich_table_layout": _RICH_TABLE_LAYOUT_CONTRACT,
        "rich_size_limits": _RICH_SIZE_LIMITS,
    },
    native_operations=[
        NativeToolOperation(
            operation="write_deliverable",
            summary="Write a Markdown, plain-text, or HTML deliverable. Only content is required.",
            mutation_kind=ToolMutationKind.CREATE,
            input_schema=_TEXT_WRITE_DELIVERABLE_SCHEMA,
            semantics=declared_default_semantics(ToolMutationKind.CREATE),
            examples=[
                {
                    "content": "## Summary\nFallback text",
                }
            ],
            side_effects=["Persists a durable deliverable after validation succeeds."],
            validator_ids=["write_deliverable.text"],
        ),
        NativeToolOperation(
            operation="rich",
            summary="Write a generic Rich Deliverable from one canonical payload source.",
            mutation_kind=ToolMutationKind.CREATE,
            input_schema=_RICH_WRITE_DELIVERABLE_SCHEMA,
            semantics=declared_default_semantics(ToolMutationKind.CREATE),
            examples=[
                {
                    "action": "rich",
                    "payload": {
                        "title": "Request trend",
                        "blocks": [
                            {
                                "type": "chart",
                                "title": "Request trend",
                                "description": "Recent request volume.",
                                "spec_version": "cognis.chart.v1",
                                "chart_type": "line",
                                "series": [
                                    {
                                        "id": "requests",
                                        "label": "Requests",
                                        "stack": "traffic",
                                        "points": [
                                            {"x": "T-1", "y": 12},
                                            {"x": "Now", "y": 18},
                                        ],
                                    }
                                ],
                                "x_axis": {"type": "category", "label": "Window"},
                                "y_axis": {
                                    "type": "linear",
                                    "label": "Requests",
                                    "unit": "req/s",
                                },
                                "stack": False,
                                "legend_position": "bottom",
                                "palette_token": "cool",
                                "source_ids": ["metrics"],
                                "source": "Metrics",
                                "source_url": "https://metrics.example.org/requests",
                                "observed_at": "2026-01-01T08:00:00+00:00",
                            }
                        ],
                        "assets": [],
                        "sources": [],
                        "datasets": [],
                        "exports": [],
                        "metadata": {},
                    },
                },
                {
                    "action": "rich",
                    "payload": {
                        "title": "Should we migrate to arm64 Bottlerocket?",
                        "blocks": [
                            {
                                "type": "research_answer",
                                "title": "Should we migrate to arm64 Bottlerocket?",
                                "answer": "Yes: it lowers node cost and matches our container images.",
                                "key_points": [
                                    "~20% lower per-node cost at equivalent throughput",
                                    "Bottlerocket's minimal OS reduces patch surface",
                                ],
                                "source_ids": ["cost-model"],
                            },
                            {
                                "type": "comparison_matrix",
                                "title": "Node option comparison",
                                "columns": [
                                    {"key": "option", "label": "Option"},
                                    {"key": "cost", "label": "Relative cost"},
                                    {"key": "ops_effort", "label": "Ops effort"},
                                ],
                                "rows": [
                                    {
                                        "option": "x86_64 Amazon Linux 2",
                                        "cost": "Baseline",
                                        "ops_effort": "Low (status quo)",
                                    },
                                    {
                                        "option": "arm64 Bottlerocket",
                                        "cost": "-20%",
                                        "ops_effort": "Medium (one-time migration)",
                                    },
                                ],
                            },
                            {
                                "type": "callout",
                                "tone": "positive",
                                "content": "Recommendation: migrate non-latency-critical workloads first.",
                            },
                        ],
                        "assets": [],
                        "sources": [{"id": "cost-model", "title": "Internal cost model"}],
                        "datasets": [],
                        "exports": [],
                        "metadata": {},
                    },
                },
            ],
            side_effects=["Persists a durable deliverable after validation succeeds."],
            validator_ids=["write_deliverable.rich"],
        ),
        NativeToolOperation(
            operation="rich:dashboard",
            summary=(
                "Author a validated native dashboard with compact metrics, "
                "structured data, and a wide presentation canvas."
            ),
            mutation_kind=ToolMutationKind.CREATE,
            input_schema=_DASHBOARD_AUTHORING_SCHEMA,
            semantics=declared_default_semantics(ToolMutationKind.CREATE),
            examples=[
                {
                    "action": "rich:dashboard",
                    "payload": {
                        key: value for key, value in DASHBOARD_SKELETON.items() if key != "metadata"
                    }
                    | {
                        "metadata": {
                            key: value
                            for key, value in DASHBOARD_SKELETON["metadata"].items()
                            if key != "presentation"
                        }
                    },
                }
            ],
            side_effects=[
                "Persists a deliverable only after the dashboard presentation validator succeeds."
            ],
            validator_ids=["write_deliverable.rich"],
        ),
        NativeToolOperation(
            operation="rich:explainer",
            summary="Teach a concept with a model and self-check. Load cognis-explainer.",
            mutation_kind=ToolMutationKind.CREATE,
            input_schema=_EXPLAINER_SCHEMA,
            semantics=declared_default_semantics(ToolMutationKind.CREATE),
            examples=[
                {
                    "action": "rich:explainer",
                    "payload": {
                        "title": "Equal shares",
                        "audience": "elementary",
                        "language": "en",
                        "blocks": [
                            {"type": "markdown", "content": "Can two slices be half a pizza?"},
                            {
                                "type": "model",
                                "version": 1,
                                "title": "Share a pizza",
                                "parameters": {
                                    "name": "fractions",
                                    "shape": "circle",
                                    "parts": 4,
                                    "selected": 2,
                                },
                                "description": "Two of four equal slices are selected.",
                                "change_description": "Select another to get more than half.",
                            },
                            {
                                "type": "steps",
                                "items": [
                                    {"title": "Divide", "content": "Make four equal slices."},
                                    {"title": "Share", "content": "Give two to each friend."},
                                ],
                            },
                            {
                                "type": "markdown",
                                "role": "example",
                                "content": "Three of six equal pieces also make half.",
                            },
                            {
                                "type": "quiz",
                                "id": "share",
                                "title": "Your turn",
                                "questions": [
                                    {
                                        "id": "pieces",
                                        "kind": "single",
                                        "prompt": "Half of eight equal pieces?",
                                        "options": [
                                            {"id": "a", "label": "Four"},
                                            {"id": "b", "label": "Three"},
                                        ],
                                        "solution": {
                                            "answer": "a",
                                            "explanation": "Two groups of four make eight.",
                                        },
                                    }
                                ],
                            },
                            {
                                "type": "section",
                                "title": "Go deeper",
                                "blocks": [
                                    {"type": "markdown", "content": "What about unequal slices?"},
                                    {"type": "source_list", "title": "Explore"},
                                ],
                            },
                        ],
                        "sources": [
                            {
                                "id": "parts",
                                "title": "PhET: Fractions Intro",
                                "url": "https://phet.colorado.edu/en/simulations/fractions-intro",
                            }
                        ],
                    },
                }
            ],
            side_effects=["Persists a validated Rich lesson."],
            validator_ids=["write_deliverable.rich"],
        ),
        NativeToolOperation(
            operation="rich:pulse",
            summary=(
                "Author a validated, visual-first Pulse Rich Deliverable using the registered "
                "composition grammar. Use meaningful icons for every metric and renderer-safe "
                "images/visual editorial cards when they clarify a decision; describe this "
                "operation before authoring."
            ),
            mutation_kind=ToolMutationKind.CREATE,
            input_schema=_PULSE_AUTHORING_SCHEMA,
            semantics=declared_default_semantics(ToolMutationKind.CREATE),
            examples=[
                {
                    "action": "rich:pulse",
                    "payload": {
                        "title": "Daily pulse",
                        **{
                            key: value
                            for key, value in PULSE_DAILY_SKELETON.items()
                            if key != "metadata"
                        },
                        "metadata": {
                            key: value
                            for key, value in PULSE_DAILY_SKELETON["metadata"].items()
                            if key != "presentation"
                        },
                    },
                }
            ],
            side_effects=[
                "Persists a deliverable only after the Pulse presentation validator succeeds."
            ],
            validator_ids=["write_deliverable.rich"],
        ),
    ],
)

ATTACH_ARTIFACT_TOOL = ToolDefinition(
    name="attach_artifact",
    description=(
        "Queue an existing persisted Cognis artifact or deliverable for presentation with the "
        "final response of this turn. Accepts only an `art_…`, `att_…`, `doc_…`, `img_…`, or `dlv_…` content "
        "reference. "
        "Local paths, URLs, filenames, and bytes must first be published as an artifact. "
        "The same content reference cannot be attached twice in one turn."
    ),
    parameters={
        "type": "object",
        "properties": {
            "content_ref": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Persisted Cognis content reference to present: `art_…`, `att_…`, `doc_…`, or `img_…` for "
                    "an artifact, or `dlv_…` for a deliverable."
                ),
            }
        },
        "required": ["content_ref"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="deliverable",
    read_only=False,
)

STEP_REQUEST_QUESTIONS_TOOL = ToolDefinition(
    name="step_request_questions",
    description=(
        "Request structured clarification while staying in this execution. Questions from "
        "children and tasks go to the responsible conversation agent, which can answer "
        "or forward to the user; direct-chat questions go to the user."
    ),
    parameters={
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "minItems": 1,
                "description": "Structured question set to ask the caller.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "Stable question identifier."},
                        "header": {
                            "type": "string",
                            "description": "Optional short section label.",
                        },
                        "question": {"type": "string", "description": "Question text."},
                        "options": {
                            "type": "array",
                            "description": "Optional selectable answers.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string"},
                                    "label": {"type": "string"},
                                    "description": {"type": "string"},
                                },
                                "required": ["id", "label"],
                            },
                        },
                        "multiple": {"type": "boolean", "description": "Allow multiple options."},
                        "allow_custom": {
                            "type": "boolean",
                            "description": "Allow a free-form custom answer.",
                        },
                        "required": {"type": "boolean", "description": "Require an answer."},
                    },
                    "required": ["id", "question"],
                },
            },
            "context": {
                "type": "object",
                "description": "Optional background context for the question set.",
            },
        },
        "required": ["questions"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

ANSWER_QUESTION_TOOL = ToolDefinition(
    name="answer_question",
    description=(
        "Answer a pending question assigned to this conversation, from a task or another "
        "execution. Use context and the user's preferences; if unsure, forward_question "
        "to the user rather than guess. This does not resolve approvals or auth requests."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question_id": {"type": "string", "minLength": 1},
            "expected_revision": {"type": "integer", "minimum": 1},
            "answers": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "question_id": {"type": "string", "minLength": 1},
                        "selected_option_ids": {"type": "array", "items": {"type": "string"}},
                        "custom_answer": {"type": "string"},
                    },
                    "required": ["question_id"],
                },
            },
        },
        "required": ["question_id", "expected_revision", "answers"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

FORWARD_QUESTION_TOOL = ToolDefinition(
    name="forward_question",
    description=(
        "Pass a pending question assigned to this conversation to the user when their input "
        "is needed. Keeps the original questions, origin, expiry, and paused execution."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question_id": {"type": "string", "minLength": 1},
            "expected_revision": {"type": "integer", "minimum": 1},
        },
        "required": ["question_id", "expected_revision"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

REQUEST_CREDENTIAL_TOOL = ToolDefinition(
    name="request_credential",
    description=(
        "Request a durable credential from the user without exposing its secret value to the "
        "LLM. This call suspends the current turn until the user approves, denies, cancels, or "
        "the request times out. Credentials come from whoever provides the executor: on a "
        "shared agent running on its owner's executor, the call returns the code "
        "owner_must_provide without asking anyone, so tell the user to ask the agent owner. "
        "Otherwise, on approval the credential is stored in the user's own store. When "
        "the user owns the current agent, it is granted to the agent before this call returns; "
        "for anyone else only the agent owner can allow it, and the result reports "
        "credential_usable_by_agent, with credential_unusable_reason not_allowed_by_agent_owner "
        "when the agent cannot use it yet. Resume the original operation using the returned "
        "credential ID when it is usable; do not ask the user for the same credential again. "
        "Without 'link' the user types the value, and 'kind' and 'label' are required. To use an "
        "item the user already keeps in a vault, find it with list_credentials(store=...) and "
        "pass 'link': no value is typed or returned, and 'kind' (derived from the item type) and "
        "'label' (default: the item name) are optional. The user only approves or denies, unless "
        "you are an operator of that vault connection (list_credentials shows operator_mode): "
        "then the link is made at once, without approval or a pause, and the result says "
        "approval: operator. When a similar credential already exists, nobody is asked and the "
        "result lists it. To keep a new value in the user's vault instead, pass 'store' with the "
        "vault: the user types the value, Cognis creates the item there and links it. For a "
        "credential that is linked already, the new value goes into its vault item; name the "
        "fields to change in required_fields (default: the password). Both need a vault "
        "connection that its owner opened for changes."
    ),
    parameters={
        "type": "object",
        "properties": {
            "credential_id": {"type": "string", "description": "Credential ID to create/update"},
            "kind": {
                "type": "string",
                "enum": list(AGENT_CREDENTIAL_KINDS),
                "description": ("Credential kind. Use 'username_password' for login credentials."),
            },
            "label": {"type": "string", "description": "Human-readable credential label"},
            "description": {"type": "string", "description": "Why this credential is needed"},
            "metadata": {
                "type": "object",
                "description": "Non-secret metadata such as login_url or domain",
            },
            "required_fields": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Expected payload fields such as username/password/token",
            },
            "agent_id": {"type": "string", "description": "Optional agent scope override"},
            "scope": {"type": "string", "description": "Credential scope (default: user)"},
            "store": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Where to keep the value: 'credentials' (default) in Cognis; 'secrets' as a "
                    "secret named credential_id, only with the manage_credentials tool; or a vault "
                    "connection name or ID ('vault' means the only one), for the kinds "
                    "username_password, token and text. A vault item is named after the label and "
                    "takes its website from metadata."
                ),
            },
            "allow_similar": {
                "type": "boolean",
                "description": "Ask even though a similar one exists, if the user needs both.",
            },
            "link": {
                "type": "object",
                "description": (
                    "Link an existing Vaultwarden item instead of asking for a value. Use the "
                    "connection_id and item_id returned by list_credentials(store=...). The credential is "
                    "always granted to you as a user credential: do not combine with scope or "
                    "agent_id."
                ),
                "properties": {
                    "connection_id": {"type": "string", "minLength": 1},
                    "item_id": {"type": "string", "minLength": 1},
                },
                "required": ["connection_id", "item_id"],
                "additionalProperties": False,
            },
        },
        "required": ["credential_id"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

REQUEST_AUTH_CHALLENGE_TOOL = ToolDefinition(
    name="request_auth_challenge",
    description=(
        "Request a live auth or MFA challenge response from the user without exposing the value to the LLM."
    ),
    parameters={
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "description": "Challenge kind such as otp_code or push_approval",
            },
            "label": {"type": "string", "description": "Short title shown to the user"},
            "message": {"type": "string", "description": "What the user should do"},
            "metadata": {
                "type": "object",
                "description": "Safe non-secret context such as origin/domain/login_url",
            },
            "required_fields": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Expected response fields, e.g. code",
            },
            "timeout_seconds": {"type": "integer", "description": "Challenge timeout in seconds"},
        },
        "required": ["kind", "label", "message"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

LIST_CREDENTIALS_TOOL = ToolDefinition(
    name="list_credentials",
    description=(
        "List credential metadata that the current agent is allowed to use, from the store of "
        "whoever provides the executor (the agent owner on a shared agent running on the "
        "owner's executor). Values are never returned. Use this to discover available "
        "credential IDs before requesting or using one. "
        "With store set to a vault connection name or ID (or 'vault' when there is only one) it "
        "lists the items of that vault instead, never values: item_id, name, type, field names, "
        "website origins, collections, and operator_mode when you operate the connection. "
        "Narrow it with 'collection' (ID or name) and 'query' (substring of the item name); the "
        "result also lists the vault's collections. To use an item, call request_credential with "
        "'link' and its connection_id and item_id; an operator needs no approval. "
        "linked_credential_id means an active link exists, not that this agent may use it: check "
        "the default store, and if it is missing there, call request_credential with that "
        "credential_id and the same link to have it granted. linked_credential_state "
        '"unavailable" means the item has a link that cannot be requested again (revoked or '
        "differently scoped) and no ID is given; ask the user instead. "
        "change_credential (see search_tools) relabels, revokes or deletes a credential."
    ),
    parameters={
        "type": "object",
        "properties": {
            "kind": {"type": "string", "description": "Optional credential kind filter"},
            "domain": {
                "type": "string",
                "description": "Optional site filter, a host or URL; also finds its subdomains",
            },
            "origin": {"type": "string", "description": "Optional origin filter"},
            "label_contains": {
                "type": "string",
                "description": "Optional case-insensitive label filter",
            },
            "store": {
                "type": "string",
                "description": (
                    "Where to list: 'cognis' (default) for the credentials you may use, or a "
                    "vault connection name or ID. 'vault' means the only vault connection."
                ),
            },
            "collection": {
                "type": "string",
                "description": "Vault only: optional collection ID or name filter",
            },
            "query": {
                "type": "string",
                "description": (
                    "Optional case-insensitive substring of the item name (vault) or of the "
                    "label (cognis)"
                ),
            },
        },
    },
    source=_SOURCE,
    category="workflow",
    read_only=True,
)

STEP_TODO_WRITE_TOOL = ToolDefinition(
    name="step_todo_write",
    description=(
        "Track progress for genuine multistep work. Keep statuses current as work changes, "
        "and complete or cancel every item before finishing. The todos array replaces the "
        "entire current list."
    ),
    parameters={
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "description": "Brief description of the task.",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed", "cancelled"],
                            "description": "Current status of the task.",
                        },
                    },
                    "required": ["content", "status"],
                },
                "description": "The updated todo list.",
            },
        },
        "required": ["todos"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

STEP_TODO_LIST_TOOL = ToolDefinition(
    name="step_todo_list",
    description="Read the durable todo list for the current step.",
    parameters={"type": "object", "properties": {}},
    source=_SOURCE,
    category="workflow",
    read_only=True,
)


# Stage 36: switch_executor — controller-handled tool that changes the
# conversation's active executor for subsequent executor-routed tool calls.
# The active executor binding persists across turns and steps until the
# next switch (by the agent or by the user via /executor). The controller
# never auto-changes it; this tool is the agent's only mutator.
SWITCH_EXECUTOR_TOOL = ToolDefinition(
    name="switch_executor",
    description=(
        "Change the active executor for subsequent tool calls in this conversation. "
        "Use when you want to keep working on a different assigned executor without "
        "specifying target_executor on every call. The target executor must be one "
        "of the executors assigned to you (primary or additional) and currently "
        "usable. Use primary executors for normal work. Additional executors are "
        "special-purpose targets and must not be used merely as fallback capacity "
        "when a primary executor is down; switch to one only when the task requires "
        "that specific machine or the user asks for it. Switch back to a primary "
        "executor after that specific work is done, and before unrelated or generic "
        "follow-up work. Switching to a non-primary (additional) executor will be "
        "flagged in your context until you switch back to a primary."
    ),
    parameters={
        "type": "object",
        "properties": {
            "executor_id": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Assigned executor id to make active. Must be one of the agent's "
                    "primary or additional executors. Additional executors are "
                    "special-purpose targets, not general fallback capacity."
                ),
            },
            "reason": {
                "type": "string",
                "description": "Brief, optional reason for the switch.",
            },
        },
        "required": ["executor_id"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

SWITCH_AGENT_PROFILE_TOOL = ToolDefinition(
    name="switch_agent_profile",
    description=(
        "Switch to another runtime profile explicitly listed as agent-switch-eligible in the "
        "current system context. Use this to match the remaining task's complexity, risk, and "
        "cost needs. Call this tool alone. The current LLM cycle ends after a successful switch "
        "and the same logical turn continues under the selected profile."
    ),
    parameters={
        "type": "object",
        "properties": {
            "profile_id": {
                "type": "string",
                "minLength": 1,
                "pattern": "\\S",
                "description": "Switch-eligible runtime profile ID.",
            },
            "reason": {
                "type": "string",
                "minLength": 1,
                "maxLength": 500,
                "pattern": "\\S",
                "description": (
                    "Concise operational reason why the remaining task needs this profile. "
                    "State decision drivers, not private chain-of-thought."
                ),
            },
        },
        "required": ["profile_id", "reason"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)


LOOP_NEXT_MIN_DELAY_SECONDS = 60
LOOP_NEXT_MAX_DELAY_SECONDS = 3600
_LOOP_NEXT_DESCRIPTION = (
    "Schedule the next iteration of the self-paced loop that started this turn. Pick a "
    "short delay while something is changing (CI running, a review in progress) and a "
    "longer one when nothing happens. Call it once before you finish; an iteration that "
    "calls neither loop_next nor loop_stop ends the loop."
)

LOOP_NEXT_TOOL = ToolDefinition(
    name="loop_next",
    description=_LOOP_NEXT_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "delay_seconds": {
                "type": "integer",
                "minimum": LOOP_NEXT_MIN_DELAY_SECONDS,
                "maximum": LOOP_NEXT_MAX_DELAY_SECONDS,
                "description": "Seconds after this iteration ends before the next one starts.",
            },
            "reason": {
                "type": "string",
                "minLength": 1,
                "maxLength": 240,
                "description": "Short reason for the chosen delay, shown in the loop status.",
            },
            "notify": {
                "type": "boolean",
                "description": (
                    "Present the next iteration's result as a separate update for the user. "
                    "Default false: the next iteration may stay quiet when nothing changed."
                ),
            },
        },
        "required": ["delay_seconds", "reason"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)

LOOP_STOP_TOOL = ToolDefinition(
    name="loop_stop",
    description=(
        "Stop the loop that started this turn because its work is done or cannot continue. "
        "No further iterations start; this turn finishes normally."
    ),
    parameters={
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "minLength": 1,
                "maxLength": 240,
                "description": "Short reason for stopping, shown to the user.",
            },
        },
        "required": ["reason"],
    },
    source=_SOURCE,
    category="workflow",
    read_only=False,
)


def loop_next_description(cache_ttl_seconds: int) -> str:
    """Return the loop_next description with the conversation's effective cache lifetime."""
    minutes = max(1, cache_ttl_seconds // 60)
    return (
        f"{_LOOP_NEXT_DESCRIPTION} The prompt cache of this conversation lasts {minutes} min: "
        f"a delay just above {minutes} min costs a full prompt rewrite, so prefer "
        f"{max(1, minutes - 1)} min or less, or a much longer wait."
    )


def workflow_tools() -> list[BaseToolDefinition]:
    """Return built-in workflow tool definitions.

    These are display-only definitions for the tool registry.
    Actual handling is done by the agent loop, not the tool router.
    """
    return [
        WRITE_DELIVERABLE_TOOL,
        ATTACH_ARTIFACT_TOOL,
        STEP_COMPLETE_TOOL,
        STEP_REQUEST_QUESTIONS_TOOL,
        ANSWER_QUESTION_TOOL,
        FORWARD_QUESTION_TOOL,
        REQUEST_CREDENTIAL_TOOL,
        REQUEST_AUTH_CHALLENGE_TOOL,
        LIST_CREDENTIALS_TOOL,
        STEP_TODO_WRITE_TOOL,
        STEP_TODO_LIST_TOOL,
        SWITCH_EXECUTOR_TOOL,
        SWITCH_AGENT_PROFILE_TOOL,
        LOOP_NEXT_TOOL,
        LOOP_STOP_TOOL,
    ]
