"""Setup's starters: bundles of apps, with integrations as optional add-ons.

A starter names packages by ID only. What a package is called and whether it is
there at all comes from the bundled package catalog, so an integration that this
version does not ship is simply not offered.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel

from cognis.core.packages.manifest import bundled_packages


@dataclass(frozen=True, slots=True)
class _Starter:
    starter_id: str
    title: str
    summary: str
    apps: tuple[str, ...] = ()
    integrations: tuple[str, ...] = ()
    default: bool = False


_STARTERS = (
    _Starter(
        "daily-brief",
        "Daily brief",
        "A morning and evening edition of your day.",
        apps=("cognis.my-day",),
        integrations=("cognis.google-workspace",),
        default=True,
    ),
    _Starter(
        "journal",
        "Journal and tasks",
        "Reminders, things you wait for and deadlines.",
        apps=("cognis.journal",),
        integrations=("cognis.todoist",),
        default=True,
    ),
    _Starter(
        "coding",
        "Coding",
        "A board for your work across projects.",
        apps=("cognis.work-board",),
        integrations=("cognis.github", "cognis.linear"),
    ),
    _Starter("research", "Research", "Web research and reports. Nothing to install."),
)


class StarterPackage(BaseModel):
    """One package of a starter."""

    package_id: str
    name: str


class StarterOption(BaseModel):
    """One starter as Setup offers it."""

    starter_id: str
    title: str
    summary: str
    apps: list[StarterPackage]
    integrations: list[StarterPackage]
    default: bool


def starter_options() -> list[StarterOption]:
    """Every starter with the packages this version ships."""
    catalog = bundled_packages()

    def packages(ids: tuple[str, ...]) -> list[StarterPackage]:
        return [
            StarterPackage(package_id=package_id, name=catalog[package_id].manifest.name)
            for package_id in ids
            if package_id in catalog
        ]

    return [
        StarterOption(
            starter_id=starter.starter_id,
            title=starter.title,
            summary=starter.summary,
            apps=packages(starter.apps),
            integrations=packages(starter.integrations),
            default=starter.default,
        )
        for starter in _STARTERS
    ]
