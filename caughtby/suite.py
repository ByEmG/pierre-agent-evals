"""Load a suite: suite.toml, its case files, and whatever the suite plugs in.

A suite is a directory:

  suite.toml          name, categories, adapters, invariants, known faults
  cases/*.toml        the cases
  cases/_fixtures.toml  optional shared worlds and long texts

The TOML files are the single source of truth for what the suite tests. Every
key is validated, so a typo fails loudly instead of silently testing nothing.
"""
from __future__ import annotations

import copy
import importlib
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .adapters import CommandAdapter, load_python
from .checks import Registry

FIXTURES_FILE = "_fixtures.toml"
SUITE_KEYS = {"name", "description", "categories", "origins", "severities", "default_sut",
              "plugin", "variant_field", "trace", "steps", "sut", "invariant", "fault"}
CASE_KEYS = {"id", "title", "category", "also", "origin", "severity", "notes", "world",
             "step", "state", "variants"}
SUT_KEYS = {"python", "command", "args", "description"}
FAULT_KEYS = {"name", "category", "origin", "summary", "expected"}


@dataclass
class Case:
    id: str
    title: str
    world: dict
    steps: list[dict]
    category: str = ""
    origin: str = ""
    severity: str = ""
    state: dict = field(default_factory=dict)
    also: list[str] = field(default_factory=list)
    notes: str = ""
    variant_of: str | None = None

    @property
    def base_id(self) -> str:
        return self.variant_of or self.id


@dataclass(frozen=True)
class Fault:
    """A known failure the system under test can switch back on."""
    name: str
    summary: str = ""
    category: str = ""
    origin: str = ""
    expected: tuple[str, ...] = ()


@dataclass
class Suite:
    root: Path
    name: str
    categories: dict[str, str]
    cases: list[Case]
    faults: dict[str, Fault]
    suts: dict[str, dict]
    default_sut: str | None
    registry: Registry

    def select(self, ids=None, category=None, variants=True) -> list[Case]:
        out = self.cases
        if ids:
            out = [c for c in out if c.id in ids or c.base_id in ids]
        if category:
            out = [c for c in out if c.category == category or category in c.also]
        if not variants:
            out = [c for c in out if not c.variant_of]
        return out

    def make_sut(self, name: str | None = None, overrides: dict | None = None):
        name = name or self.default_sut
        if name not in self.suts:
            raise ValueError(f"unknown adapter {name!r}; suite.toml defines: {sorted(self.suts)}")
        cfg = self.suts[name]
        args = {**cfg.get("args", {}), **(overrides or {})}
        if "command" in cfg:
            return CommandAdapter([part.format(**args) for part in cfg["command"]], self.root, name)
        sut = load_python(cfg["python"], args)
        if not hasattr(sut, "name"):
            sut.name = name
        return sut


def _check_keys(where: str, given, allowed) -> None:
    unknown = set(given) - set(allowed)
    if unknown:
        raise ValueError(f"{where}: unknown key(s) {sorted(unknown)}; allowed: {sorted(allowed)}")


def _choice(where: str, key: str, value: str, allowed) -> None:
    if allowed and value not in allowed:
        raise ValueError(f"{where}: {key} {value!r} not in {sorted(allowed)}")


def _build(raw: dict, cfg: dict, fixtures: dict, registry: Registry, source: str) -> list[Case]:
    where = f"{source} case {raw.get('id', '?')}"
    _check_keys(where, raw, CASE_KEYS)
    for required in ("id", "title", "step"):
        if required not in raw:
            raise ValueError(f"{where}: missing {required!r}")
    categories = cfg["categories"]
    if categories and "category" not in raw:
        raise ValueError(f"{where}: missing 'category'; the suite defines {sorted(categories)}")
    _choice(where, "category", raw.get("category", ""), categories)
    for extra in raw.get("also", []):
        _choice(where, "also", extra, categories)
    _choice(where, "origin", raw.get("origin", ""), cfg.get("origins", []) if "origin" in raw else [])
    _choice(where, "severity", raw.get("severity", ""),
            cfg.get("severities", []) if "severity" in raw else [])

    patch = dict(raw.get("world", {}))
    worlds = fixtures.get("world", {})
    base_name = patch.pop("base", "default")
    if base_name not in worlds and (base_name != "default" or worlds):
        raise ValueError(f"{where}: unknown world {base_name!r}; fixtures define {sorted(worlds)}")
    world = registry.world_resolver(copy.deepcopy(worlds.get(base_name, {})), patch, where)

    step_kinds, steps = cfg.get("steps"), []
    for n, step in enumerate(copy.deepcopy(raw["step"]), start=1):
        at = f"{where} step {n}"
        if step_kinds is not None:
            if step.get("kind") not in step_kinds:
                raise ValueError(f"{at}: kind must be one of {sorted(step_kinds)}")
            allowed = set(step_kinds[step["kind"]]) | {"kind", "expect"}
            _check_keys(at, [k.removesuffix("_ref") for k in step], allowed)
        for key in [k for k in step if k.endswith("_ref")]:
            if step[key] not in fixtures.get("texts", {}):
                raise ValueError(f"{at}: unknown {key} {step[key]!r}")
            step[key.removesuffix("_ref")] = fixtures["texts"][step.pop(key)]
        step.setdefault("expect", {})
        registry.validate_expect(step["expect"], f"{at} expect")
        registry.step_validator(step, world, at)
        steps.append(step)

    state = raw.get("state", {})
    registry.validate_state(state, where)

    case = Case(id=str(raw["id"]), title=raw["title"], category=raw.get("category", ""),
                origin=raw.get("origin", ""), severity=raw.get("severity", ""), world=world,
                steps=steps, state=state, also=raw.get("also", []),
                notes=raw.get("notes", "").strip())
    built = [case]
    variant_field = cfg.get("variant_field", "text")
    for n, text in enumerate(raw.get("variants", []), start=1):
        variant = copy.deepcopy(case)
        variant.id, variant.variant_of = f"{case.id}~{n}", case.id
        target = next((s for s in variant.steps if variant_field in s), None)
        if target is None:
            raise ValueError(f"{where}: variants need a step with a {variant_field!r} field")
        target[variant_field] = text
        built.append(variant)
    return built


def load_suite(directory: str | Path = ".") -> Suite:
    root = Path(directory).resolve()
    config = root / "suite.toml"
    if not config.exists():
        raise FileNotFoundError(f"{root} is not a suite: there is no suite.toml. "
                                "Create one with: caughtby init <directory>")
    cfg = tomllib.loads(config.read_text())
    _check_keys("suite.toml", cfg, SUITE_KEYS)
    categories = cfg.get("categories", {})
    cfg["categories"] = categories if isinstance(categories, dict) else {c: "" for c in categories}

    registry = Registry(trace_fields=cfg.get("trace"))
    if "plugin" in cfg:
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        importlib.import_module(cfg["plugin"]).register(registry)
    for invariant in cfg.get("invariant", []):
        registry.add_builtin(invariant)

    suts = cfg.get("sut", {})
    for name, sut in suts.items():
        _check_keys(f"suite.toml sut.{name}", sut, SUT_KEYS)
        if ("python" in sut) == ("command" in sut):
            raise ValueError(f"suite.toml sut.{name}: give exactly one of 'python' or 'command'")
    if "plugin" not in cfg and any("python" in s for s in suts.values()) and str(root) not in sys.path:
        sys.path.insert(0, str(root))

    cases_dir = root / "cases"
    fixtures_path = cases_dir / FIXTURES_FILE
    fixtures = tomllib.loads(fixtures_path.read_text()) if fixtures_path.exists() else {}
    cases: list[Case] = []
    for path in sorted(cases_dir.glob("*.toml")):
        if path.name == FIXTURES_FILE:
            continue
        for raw in tomllib.loads(path.read_text()).get("case", []):
            cases.extend(_build(raw, cfg, fixtures, registry, path.name))
    ids = [c.id for c in cases]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate case id(s): {sorted(duplicates)}")

    faults: dict[str, Fault] = {}
    for raw in cfg.get("fault", []):
        _check_keys(f"suite.toml fault {raw.get('name', '?')}", raw, FAULT_KEYS)
        fault = Fault(**{**raw, "expected": tuple(str(e) for e in raw.get("expected", []))})
        missing = set(fault.expected) - set(ids)
        if missing:
            raise ValueError(f"suite.toml fault {fault.name}: expected case(s) {sorted(missing)} do not exist")
        faults[fault.name] = fault

    return Suite(root=root, name=cfg.get("name", root.name), categories=cfg["categories"],
                 cases=sorted(cases, key=lambda c: c.id), faults=faults, suts=suts,
                 default_sut=cfg.get("default_sut") or next(iter(suts), None), registry=registry)
