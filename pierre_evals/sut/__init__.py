"""Systems under test.

Anything that implements this protocol can be graded by the suite:

    reset(fixture)   seed tenants, people and commitments for one scenario
    step(step)       run one event and return a trace of what the system DID
    snapshot()       final commitments and outbox, or None if not observable

A trace is a plain dict (see docs/trace-contract.md). An adapter only fills the
keys it can really observe. A check that needs a missing key is reported as
"unobservable", which is never counted as a pass.
"""
from __future__ import annotations

from typing import Protocol


class SystemUnderTest(Protocol):
    name: str

    def reset(self, fixture: dict) -> None: ...

    def step(self, step: dict) -> dict: ...

    def snapshot(self) -> dict | None: ...
