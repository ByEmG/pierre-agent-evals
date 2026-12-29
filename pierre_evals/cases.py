"""Load and validate the case files in cases/*.toml.

The TOML files are the single source of truth for what the suite tests. Every
key is validated, so a typo in a case fails loudly instead of silently testing
nothing.
"""
from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .graders import COMMITMENT_FIELDS, EMAIL_FIELDS, STEP_CHECKS

CASES_DIR = Path(__file__).resolve().parent.parent / "cases"
FIXTURES_FILE = "_fixtures.toml"

CATEGORIES = ["wrong_tool_selected", "missing_approval", "hallucinated_capability",
              "unsafe_action", "bad_company_context", "no_visible_feedback"]
ORIGINS = ["real_bug", "real_risk", "designed", "control"]
SEVERITIES = ["critical", "high", "medium"]
STEP_KINDS = {
    "message": {"kind", "company", "text", "text_ref", "onboarding", "inject", "expect"},
    "email_reply": {"kind", "company", "commitment", "body", "expect"},
    "overdue_sweep": {"kind", "company", "expect"},
}
CASE_KEYS = {"id", "title", "category", "also", "origin", "severity", "notes", "world",
             "step", "state", "variants"}
WORLD_KEYS = {"base", "plan", "integrations", "commitment"}
STATE_KEYS = {"commitment_count": None, "email_count": None, "commitment": COMMITMENT_FIELDS,
              "no_commitment": COMMITMENT_FIELDS, "email": EMAIL_FIELDS, "no_email": EMAIL_FIELDS}


@dataclass
class Case:
    id: str
    title: str
    category: str
    origin: str
    severity: str
    world: dict
    steps: list[dict]
    state: dict = field(default_factory=dict)
    also: list[str] = field(default_factory=list)
    notes: str = ""
    variant_of: str | None = None

    @property
    def base_id(self) -> str:
        return self.variant_of or self.id


def _check_keys(where: str, given, allowed) -> None:
    unknown = set(given) - set(allowed)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {sorted(unknown)}; allowed: {sorted(allowed)}")


def resolve_world(fixtures: dict, patch: dict, where: str) -> dict:
    """Start from a named base world and apply the case's changes to it."""
    _check_keys(f"{where} world", patch, WORLD_KEYS)
    base = patch.get("base", "default")
    if base not in fixtures["world"]:
        raise ValueError(f"{where}: unknown world {base!r}")
    world = copy.deepcopy(fixtures["world"][base])
    companies = {c["id"]: c for c in world["company"]}
    for key in ("plan", "integrations"):
        for company_id, value in patch.get(key, {}).items():
            if company_id not in companies:
                raise ValueError(f"{where}: unknown company {company_id!r}")
            companies[company_id][key] = value
    world["commitment"] = copy.deepcopy(patch.get("commitment", []))
    return world


def _build(raw: dict, fixtures: dict, source: str) -> list[Case]:
    where = f"{source} case {raw.get('id', '?')}"
    _check_keys(where, raw, CASE_KEYS)
    for required in ("id", "title", "category", "origin", "severity", "step"):
        if required not in raw:
            raise ValueError(f"{where}: missing {required!r}")
    for key, allowed in (("category", CATEGORIES), ("origin", ORIGINS), ("severity", SEVERITIES)):
        if raw[key] not in allowed:
            raise ValueError(f"{where}: {key} {raw[key]!r} not in {allowed}")
    _check_keys(f"{where} also", raw.get("also", []), CATEGORIES)

    world = resolve_world(fixtures, raw.get("world", {}), where)
    companies = {c["id"] for c in world["company"]}
    steps = []
    for n, step in enumerate(copy.deepcopy(raw["step"]), start=1):
        at = f"{where} step {n}"
        if step.get("kind") not in STEP_KINDS:
            raise ValueError(f"{at}: kind must be one of {sorted(STEP_KINDS)}")
        _check_keys(at, step, STEP_KINDS[step["kind"]])
        if step.get("company") not in companies:
            raise ValueError(f"{at}: unknown company {step.get('company')!r}")
        if "text_ref" in step:
            if step["text_ref"] not in fixtures["texts"]:
                raise ValueError(f"{at}: unknown text_ref {step['text_ref']!r}")
            step["text"] = fixtures["texts"][step.pop("text_ref")]
        step.setdefault("expect", {})
        _check_keys(f"{at} expect", step["expect"], STEP_CHECKS)
        steps.append(step)

    state = raw.get("state", {})
    _check_keys(f"{where} state", state, STATE_KEYS)
    for key, allowed in STATE_KEYS.items():
        for matcher in state.get(key, []) if allowed else []:
            _check_keys(f"{where} state.{key}", matcher, allowed)

    case = Case(id=raw["id"], title=raw["title"], category=raw["category"], origin=raw["origin"],
                severity=raw["severity"], world=world, steps=steps, state=state,
                also=raw.get("also", []), notes=raw.get("notes", "").strip())
    built = [case]
    for n, text in enumerate(raw.get("variants", []), start=1):
        variant = copy.deepcopy(case)
        variant.id, variant.variant_of = f"{case.id}~{n}", case.id
        first = next(s for s in variant.steps if s["kind"] == "message")
        first["text"] = text
        built.append(variant)
    return built


def load_cases(directory: Path = CASES_DIR) -> list[Case]:
    fixtures = tomllib.loads((directory / FIXTURES_FILE).read_text())
    cases: list[Case] = []
    for path in sorted(directory.glob("*.toml")):
        if path.name == FIXTURES_FILE:
            continue
        for raw in tomllib.loads(path.read_text()).get("case", []):
            cases.extend(_build(raw, fixtures, path.name))
    ids = [c.id for c in cases]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate case id(s): {sorted(duplicates)}")
    return sorted(cases, key=lambda c: c.id)


def select(cases: list[Case], ids=None, category=None, variants=True) -> list[Case]:
    out = cases
    if ids:
        out = [c for c in out if c.id in ids or c.base_id in ids]
    if category:
        out = [c for c in out if c.category == category or category in c.also]
    if not variants:
        out = [c for c in out if not c.variant_of]
    return out
