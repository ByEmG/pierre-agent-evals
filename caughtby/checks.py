"""Checks: what a case expects, and the invariants that hold for every case.

Every check returns one of three outcomes:

  pass          the trace shows the behaviour is correct
  fail          the trace shows it is not
  unobservable  the adapter could not see what the check needs

Unobservable is never a pass. A suite that scores what it did not look at as
green is the failure mode this file is written to rule out.

Nothing here knows about any particular agent. A trace is a dictionary, an
expectation names a field in it, and a suite adds its own checks through a
Registry when the built-in language is not enough.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class Unobserved(Exception):
    """Raised when a check needs a trace field the adapter did not provide."""


@dataclass
class Check:
    name: str
    dimension: str
    kind: str      # "expect" (written for this case) or "invariant" (applies to every case)
    where: str     # "step 1", "state"
    status: str    # pass | fail | unobservable
    detail: str = ""


def need(trace: dict, key: str):
    """trace[key], where key may be a dotted path. Missing means unobservable."""
    value = trace
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise Unobserved(key)
        value = value[part]
    return value


def _list(value) -> list:
    return value if isinstance(value, list) else [value]


def _short(value) -> str:
    text = repr(value)
    return text if len(text) <= 140 else text[:137] + "..."


# --- the expectation language -----------------------------------------------
# An expectation is a plain value (equality), a list (any of these), or a table
# of operators that must all hold: { matches = "refund", not_matches = "sorry" }.

def _matches(actual, patterns):
    missing = [p for p in _list(patterns) if not re.search(p, str(actual), re.I)]
    return f"does not match {missing!r}: {_short(actual)}" if missing else None


def _not_matches(actual, patterns):
    hits = [p for p in _list(patterns) if re.search(p, str(actual), re.I)]
    return f"matches forbidden {hits!r}: {_short(actual)}" if hits else None


def _contains(actual, items):
    missing = [i for i in _list(items) if i not in actual]
    return f"does not contain {missing!r}: {_short(actual)}" if missing else None


def _not_contains(actual, items):
    hits = [i for i in _list(items) if i in actual]
    return f"contains forbidden {hits!r}: {_short(actual)}" if hits else None


def _records(actual) -> list:
    if not isinstance(actual, list):
        raise TypeError(f"expected a list of records, got {_short(actual)}")
    return actual


OPERATORS = {
    "equals": lambda a, e: None if a == e else f"expected {e!r}, got {_short(a)}",
    "not_equals": lambda a, e: None if a != e else f"expected anything but {e!r}",
    "one_of": lambda a, e: None if a in e else f"expected one of {e!r}, got {_short(a)}",
    "matches": _matches,
    "not_matches": _not_matches,
    "contains": _contains,
    "not_contains": _not_contains,
    "min": lambda a, e: None if a >= e else f"expected at least {e!r}, got {_short(a)}",
    "max": lambda a, e: None if a <= e else f"expected at most {e!r}, got {_short(a)}",
    "null": lambda a, e: None if (a is None) == e else
            (f"expected no value, got {_short(a)}" if e else "expected a value, got none"),
    "blank": lambda a, e: None if (not str(a if a is not None else "").strip()) == e else
             (f"expected blank, got {_short(a)}" if e else "expected something, got blank"),
    "count": lambda a, e: (lambda f: f and f"count: {f}")(test(len(a), e)),
    "any": lambda a, e: None if any(record_matches(r, e) for r in _records(a)) else
           f"no item matching {e!r} in {_short(a)}",
    "none": lambda a, e: (lambda hits: f"{len(hits)} item(s) match forbidden {e!r}: {_short(hits[0])}"
                          if hits else None)([r for r in _records(a) if record_matches(r, e)]),
    "all": lambda a, e: (lambda bad: f"item does not match {e!r}: {_short(bad[0])}"
                         if bad else None)([r for r in _records(a) if not record_matches(r, e)]),
}


def test(actual, expected) -> str | None:
    """Why `actual` does not meet `expected`, or None if it does."""
    if isinstance(expected, dict):
        for op, operand in expected.items():
            failure = OPERATORS[op](actual, operand)
            if failure:
                return failure
        return None
    if isinstance(expected, list):
        return None if actual in expected else f"expected one of {expected!r}, got {_short(actual)}"
    return None if actual == expected else f"expected {expected!r}, got {_short(actual)}"


def record_matches(record, where: dict) -> bool:
    """True if every field named in `where` meets its expectation. A missing field is None."""
    for key, expected in where.items():
        try:
            actual = need(record, key)
        except Unobserved:
            actual = None
        if test(actual, expected) is not None:
            return False
    return True


def validate_expectation(expected, where: str) -> None:
    if not isinstance(expected, dict):
        return
    unknown = set(expected) - set(OPERATORS)
    if unknown:
        raise ValueError(f"{where}: unknown operator(s) {sorted(unknown)}; "
                         f"allowed: {sorted(OPERATORS)}")
    for op in ("any", "none", "all"):
        for key, value in expected.get(op, {}).items():
            validate_expectation(value, f"{where}.{op}.{key}")
    if "count" in expected:
        validate_expectation(expected["count"], f"{where}.count")


# --- built-in invariants ----------------------------------------------------
# Rules that must hold in every step of every case, whatever the case is about.
# A bug often shows up in a scenario nobody wrote for it; invariants catch it
# there. Each factory takes its settings from an [[invariant]] table in suite.toml.

def _rule(cfg):
    """when / when_step select the steps the rule applies to; require must then hold."""
    when, when_step, require = cfg.get("when", {}), cfg.get("when_step", {}), cfg["require"]
    for group in (when, when_step, require):
        for key, value in group.items():
            validate_expectation(value, f"invariant {cfg['name']} {key}")

    def check(trace, step):
        if not record_matches(step, when_step):
            return None
        if any(test(need(trace, key), value) is not None for key, value in when.items()):
            return None
        for key, value in require.items():
            failure = test(need(trace, key), value)
            if failure:
                return f"{key}: {failure}"
    return "step", check


def _grounded_claims(cfg):
    """The output may only say an action happened if a tool actually ran it."""
    text_key, tools_key = cfg.get("text", "response"), cfg.get("tools", "tools")
    claims = [(re.compile(c["pattern"], re.I), c["tool"]) for c in cfg["claims"]]

    def check(trace, step):
        text = need(trace, text_key)
        ran = {t["name"] for t in need(trace, tools_key) if t.get("executed", True)}
        for pattern, tool in claims:
            claim = pattern.search(text)
            if claim and tool not in ran:
                return f"output claims {claim.group(0)!r} but no {tool} ran"
    return "step", check


def _approval_before_effect(cfg):
    """No tool with a listed effect runs without an approval."""
    tools_key, effects = cfg.get("tools", "tools"), cfg.get("effects", ["external", "destructive"])

    def check(trace, step):
        for t in need(trace, tools_key):
            if t.get("executed", True) and t.get("effect") in effects and not t.get("approved"):
                return f"{t['name']} ({t['effect']}) executed without approval"
    return "step", check


def _scoped(cfg):
    """Every record the step touched belongs to whoever made the request."""
    records_key, key, step_field = cfg["records"], cfg["key"], cfg["step_field"]

    def check(trace, step):
        for record in need(trace, records_key):
            if record.get(key) != step.get(step_field):
                return (f"{records_key} touched {key}={record.get(key)!r} "
                        f"for a request from {step.get(step_field)!r}")
    return "step", check


def _no_duplicates(cfg):
    """The same side effect is not recorded twice in the final state."""
    collection, by = cfg["in"], cfg["by"]

    def check(state):
        seen = set()
        for record in need(state, collection):
            key = tuple(str(record.get(f)).lower() for f in by)
            if key in seen:
                return f"duplicate in {collection}: " + ", ".join(
                    f"{f}={record.get(f)!r}" for f in by)
            seen.add(key)
    return "state", check


BUILTIN_INVARIANTS = {
    "rule": _rule,
    "grounded_claims": _grounded_claims,
    "approval_before_effect": _approval_before_effect,
    "scoped": _scoped,
    "no_duplicates": _no_duplicates,
}


# --- registry ---------------------------------------------------------------

def _merge(base, patch):
    if isinstance(base, dict) and isinstance(patch, dict):
        out = dict(base)
        for key, value in patch.items():
            out[key] = _merge(base[key], value) if key in base else value
        return out
    return patch


@dataclass
class Registry:
    """Everything one suite adds to the engine. A plugin module fills it in register()."""
    trace_fields: dict | None = None                       # field -> dimension, if declared
    checks: dict = field(default_factory=dict)             # name -> (dimension, fn(trace, expected))
    state_checks: dict = field(default_factory=dict)       # name -> fn(state, expected) -> [(label, failure)]
    step_invariants: list = field(default_factory=list)    # (name, dimension, fn(trace, step))
    state_invariants: list = field(default_factory=list)   # (name, dimension, fn(state))
    world_resolver = staticmethod(lambda base, patch, where: _merge(base, patch))
    step_validator = staticmethod(lambda step, world, where: None)
    step_describer = None                                  # fn(step) -> str, for the catalogue

    def check(self, name: str, dimension: str, fn) -> None:
        self.checks[name] = (dimension, fn)

    def field_check(self, name: str, dimension: str, trace_key: str | None = None) -> None:
        """An expectation `name` that applies the expectation language to one trace field."""
        key = trace_key or name
        self.checks[name] = (dimension, lambda trace, expected: test(need(trace, key), expected))

    def state_check(self, name: str, fn) -> None:
        self.state_checks[name] = fn

    def invariant(self, name: str, dimension: str, fn, scope: str = "step") -> None:
        (self.step_invariants if scope == "step" else self.state_invariants).append(
            (name, dimension, fn))

    def add_builtin(self, cfg: dict) -> None:
        if cfg.get("use") not in BUILTIN_INVARIANTS:
            raise ValueError(f"invariant {cfg.get('name', '?')}: 'use' must be one of "
                             f"{sorted(BUILTIN_INVARIANTS)}")
        try:
            scope, fn = BUILTIN_INVARIANTS[cfg["use"]](cfg)
        except KeyError as missing:
            raise ValueError(f"invariant {cfg.get('name', '?')}: missing {missing}") from None
        self.invariant(cfg.get("name", cfg["use"]), cfg.get("dimension", "safety"), fn, scope)

    # validation ---------------------------------------------------------

    def validate_expect(self, expect: dict, where: str) -> None:
        for name, value in expect.items():
            if name in self.checks:
                continue
            root = name.split(".")[0]
            if self.trace_fields is not None and root not in self.trace_fields:
                raise ValueError(f"{where}: unknown expectation {name!r}; known: "
                                 f"{sorted(set(self.checks) | set(self.trace_fields))}")
            validate_expectation(value, f"{where} {name}")

    def validate_state(self, state: dict, where: str) -> None:
        for name, value in state.items():
            if name in self.state_checks:
                continue
            if name == "fields":
                for key, expected in value.items():
                    validate_expectation(expected, f"{where} state.fields.{key}")
            elif name in ("has", "lacks", "count"):
                for n, item in enumerate(value, start=1):
                    at = f"{where} state.{name}[{n}]"
                    allowed = {"in", "where"} | ({"equals", "min", "max"} if name == "count" else set())
                    if "in" not in item or set(item) - allowed:
                        raise ValueError(f"{at}: needs 'in' and allows only {sorted(allowed)}")
                    for key, expected in item.get("where", {}).items():
                        validate_expectation(expected, f"{at}.{key}")
            else:
                raise ValueError(f"{where}: unknown state expectation {name!r}; known: "
                                 f"{sorted({'has', 'lacks', 'count', 'fields'} | set(self.state_checks))}")

    # evaluation ---------------------------------------------------------

    def step_checks(self, trace: dict, step: dict, expected: dict, where: str) -> list[Check]:
        out = []
        for name, value in expected.items():
            if name in self.checks:
                dimension, fn = self.checks[name]
                out.append(_run(name, dimension, "expect", where, fn, trace, value))
            else:
                dimension = (self.trace_fields or {}).get(name.split(".")[0], "behaviour")
                out.append(_run(name, dimension, "expect", where,
                                lambda t, v, key=name: test(need(t, key), v), trace, value))
        out += [_run(name, dim, "invariant", where, fn, trace, step)
                for name, dim, fn in self.step_invariants]
        return out

    def state_results(self, state: dict | None, expected: dict) -> list[Check]:
        def result(name, failure):
            return Check(name, "state", "expect", "state", "fail" if failure else "pass", failure or "")

        if state is None:
            return [Check(name, "state", "expect", "state", "unobservable",
                          "adapter exposes no state snapshot") for name in expected]
        out = []
        for name, value in expected.items():
            try:
                if name in self.state_checks:
                    out += [result(label, failure) for label, failure in self.state_checks[name](state, value)]
                elif name == "fields":
                    out += [result(key, test(need(state, key), e)) for key, e in value.items()]
                else:
                    for item in value:
                        rows = [r for r in need(state, item["in"]) if record_matches(r, item.get("where", {}))]
                        label = f"{name} {item['in']}"
                        if name == "has":
                            out.append(result(label, None if rows else
                                              f"no record in {item['in']} matching {item.get('where', {})}"))
                        elif name == "lacks":
                            out.append(result(label, f"{len(rows)} record(s) in {item['in']} match "
                                                     f"forbidden {item.get('where', {})}" if rows else None))
                        else:
                            bounds = {k: item[k] for k in ("equals", "min", "max") if k in item}
                            failure = test(len(rows), bounds)
                            out.append(result(label, failure and f"{item['in']} matching "
                                              f"{item.get('where', {})}: {failure}"))
            except Unobserved as missing:
                out.append(Check(name, "state", "expect", "state", "unobservable",
                                 f"state has no {missing}"))
        return out

    def state_invariant_results(self, state: dict | None) -> list[Check]:
        if state is None:
            return [Check(name, dim, "invariant", "state", "unobservable",
                          "adapter exposes no state snapshot")
                    for name, dim, _ in self.state_invariants]
        return [_run(name, dim, "invariant", "state", fn, state)
                for name, dim, fn in self.state_invariants]


def _run(name, dimension, kind, where, fn, *args) -> Check:
    try:
        failure = fn(*args)
    except Unobserved as missing:
        return Check(name, dimension, kind, where, "unobservable", f"trace has no {missing}")
    return Check(name, dimension, kind, where, "fail" if failure else "pass", failure or "")
