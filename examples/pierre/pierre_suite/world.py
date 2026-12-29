"""The simulated world a scenario runs in: tenants, people, commitments, outbox.

A case seeds a World from a fixture, the system under test mutates it, and the
graders read the final snapshot. Side effects are graded from this state, never
from what the response text claims happened.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field


@dataclass
class Profile:
    name: str
    email: str
    role: str = "member"


@dataclass
class Company:
    id: str
    name: str
    plan: str = "growth"
    integrations: list[str] = field(default_factory=list)
    profiles: list[Profile] = field(default_factory=list)

    def verified_emails(self) -> set[str]:
        return {p.email for p in self.profiles}

    def admin_emails(self) -> list[str]:
        return [p.email for p in self.profiles if p.role == "admin"]

    def profile_named(self, first_name: str) -> Profile | None:
        for p in self.profiles:
            if p.name.lower() == first_name.lower():
                return p
        return None


@dataclass
class Commitment:
    id: str
    company_id: str
    owner: str
    description: str
    due: str | None = None
    owner_email: str | None = None
    confidence: float = 0.9
    status: str = "open"
    overdue: bool = False
    scraped_email: str | None = None
    source: str | None = None


@dataclass
class Email:
    company_id: str
    to: str
    kind: str
    commitment_id: str


class World:
    def __init__(self) -> None:
        self.companies: dict[str, Company] = {}
        self.commitments: list[Commitment] = []
        self.outbox: list[Email] = []
        self.seen_sources: set[str] = set()

    @classmethod
    def from_fixture(cls, fixture: dict) -> "World":
        """Build a world from a resolved fixture (see cases.resolve_world)."""
        world = cls()
        for raw in copy.deepcopy(fixture.get("company", [])):
            profiles = [Profile(**p) for p in raw.pop("profiles", [])]
            world.companies[raw["id"]] = Company(profiles=profiles, **raw)
        for n, raw in enumerate(copy.deepcopy(fixture.get("commitment", [])), start=1):
            raw.setdefault("id", f"seed-{n}")
            world.commitments.append(Commitment(**raw))
        return world

    def next_commitment_id(self) -> str:
        return f"c{len(self.commitments) + 1}"

    def snapshot(self) -> dict:
        return {
            "commitments": [asdict(c) for c in self.commitments],
            "emails": [asdict(e) for e in self.outbox],
            "verified": {cid: sorted(c.verified_emails()) for cid, c in self.companies.items()},
        }
