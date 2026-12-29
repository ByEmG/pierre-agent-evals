"""Adapter that runs ArcFlow's real routing code.

Needs a checkout of the ArcFlow repository and Node 22.18 or newer. For each
user message it executes the production functions (detectAgent,
requiresHumanApproval, agentAllowed) through adapters/arcflow_routing.mjs and
reports what they decided:

  agent_detected, agent_used, requires_approval, plan_gate

Nothing else is observable this way. Classification, extraction and the
response are model calls, and side effects need a database, so every check on
those is reported as unobservable. Routing fields are only reported for
messages the direct-command path would handle; which messages those are is
decided by the reference classifier stand-in, because the real one is a model.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .reference import classify

RUNNER = Path(__file__).resolve().parents[2] / "adapters" / "arcflow_routing.mjs"


class ArcflowRouting:
    def __init__(self, checkout: str) -> None:
        self.checkout = Path(checkout).resolve()
        if not (self.checkout / "src" / "agents" / "intent-classifier.ts").exists():
            raise FileNotFoundError(f"{self.checkout} is not an ArcFlow checkout")
        self.plans: dict[str, str] = {}
        self.name = "arcflow routing code"

    def reset(self, fixture: dict) -> None:
        self.plans = {c["id"]: c.get("plan", "starter") for c in fixture["company"]}

    def step(self, step: dict) -> dict:
        text = step.get("text", "")
        if step["kind"] != "message" or not text.strip() or classify(text) != "DIRECT_COMMAND":
            return {}
        request = json.dumps([{"text": text, "plan": self.plans[step["company"]]}])
        done = subprocess.run(["node", "--no-warnings", str(RUNNER), str(self.checkout)],
                              input=request, capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise RuntimeError(done.stderr.strip().splitlines()[-1] if done.stderr.strip()
                               else "arcflow_routing.mjs failed")
        return json.loads(done.stdout)[0]

    def snapshot(self) -> None:
        return None
