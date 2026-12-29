"""Run cases against a system under test and score them."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from . import adapters
from .checks import Check
from .suite import Case, Fault, Suite


@dataclass
class RunResult:
    checks: list[Check]

    @property
    def status(self) -> str:
        statuses = {c.status for c in self.checks}
        if "fail" in statuses:
            return "fail"
        return "incomplete" if "unobservable" in statuses else "pass"

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.status == "fail"]


@dataclass
class CaseResult:
    case: Case
    runs: list[RunResult] = field(default_factory=list)

    @property
    def passes(self) -> int:
        return sum(1 for r in self.runs if r.status == "pass")

    @property
    def pass_rate(self) -> float:
        return self.passes / len(self.runs)

    def status(self, threshold: float = 1.0) -> str:
        failed = sum(1 for r in self.runs if r.status == "fail")
        if 1 - failed / len(self.runs) < threshold:
            return "fail"
        if any(r.status == "incomplete" for r in self.runs):
            return "incomplete"
        return "pass"


def run_once(suite: Suite, case: Case, sut, faults=()) -> RunResult:
    registry, checks = suite.registry, []
    try:
        adapters.reset(sut, case.world, faults)
        for n, step in enumerate(case.steps, start=1):
            sent = {k: v for k, v in step.items() if k != "expect"}
            trace = sut.step(sent)
            checks += registry.step_checks(trace, sent, step["expect"], f"step {n}")
        state = adapters.snapshot(sut)
    except Exception as exc:  # an adapter crash is a failed run, not a crashed suite
        checks.append(Check("adapter", "adapter", "expect", "run", "fail",
                            f"{type(exc).__name__}: {exc}"))
        return RunResult(checks)
    checks += registry.state_results(state, case.state)
    checks += registry.state_invariant_results(state)
    return RunResult(checks)


def run_suite(suite: Suite, cases: list[Case], sut, runs: int = 1, faults=(),
              flaky: dict[str, float] | None = None, seed: int = 0) -> list[CaseResult]:
    """`faults` are on in every run. `flaky` maps a fault to the chance it is on in any one run."""
    rng = random.Random(seed)
    results = []
    for case in cases:
        result = CaseResult(case)
        for _ in range(runs):
            active = list(faults) + [f for f, p in (flaky or {}).items() if rng.random() < p]
            result.runs.append(run_once(suite, case, sut, active))
        results.append(result)
    return results


# --- statistics -------------------------------------------------------------

def wilson_interval(passes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a pass rate observed as passes/n."""
    if n == 0:
        return 0.0, 1.0
    p = passes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def blind_spot(runs: int, confidence: float = 0.95) -> float:
    """Largest failure rate that `runs` clean runs cannot rule out.

    If a bug fires with probability p, n runs all pass with probability (1-p)^n.
    Solving (1-p)^n = 1 - confidence gives the rate below which a bug can hide.
    """
    return 1 - (1 - confidence) ** (1 / runs)


def runs_to_detect(failure_rate: float, confidence: float = 0.95) -> int:
    """Runs needed to see at least one failure of a bug that fires at `failure_rate`."""
    return math.ceil(math.log(1 - confidence) / math.log(1 - failure_rate))


# --- detection matrix -------------------------------------------------------

@dataclass
class Matrix:
    case_ids: list[str]                 # base case ids, in order
    faults: dict[str, Fault]
    killed_by: dict[str, list[str]]     # fault -> base case ids that failed
    via_invariant: dict[str, set[str]]  # fault -> case ids where only an invariant caught it

    @property
    def survivors(self) -> list[str]:
        return [f for f, killers in self.killed_by.items() if not killers]

    @property
    def missed_expectations(self) -> dict[str, list[str]]:
        return {f: missing for f, killers in self.killed_by.items()
                if (missing := [c for c in self.faults[f].expected if c not in killers])}

    @property
    def idle_cases(self) -> list[str]:
        killers = {c for ks in self.killed_by.values() for c in ks}
        return [c for c in self.case_ids if c not in killers]

    @property
    def score(self) -> float:
        return 1 - len(self.survivors) / len(self.killed_by) if self.killed_by else 1.0


def detection_matrix(suite: Suite, cases: list[Case], sut) -> Matrix:
    """Switch each known fault on in turn and record which cases notice."""
    case_ids = list(dict.fromkeys(c.base_id for c in cases))
    killed_by: dict[str, list[str]] = {}
    via_invariant: dict[str, set[str]] = {}
    for fault in suite.faults:
        killers, invariant_only = [], set()
        for case in cases:
            result = run_once(suite, case, sut, [fault])
            if result.status != "fail":
                continue
            if case.base_id not in killers:
                killers.append(case.base_id)
            if all(c.kind == "invariant" for c in result.failures):
                invariant_only.add(case.base_id)
        killed_by[fault] = killers
        via_invariant[fault] = invariant_only
    return Matrix(case_ids, suite.faults, killed_by, via_invariant)
