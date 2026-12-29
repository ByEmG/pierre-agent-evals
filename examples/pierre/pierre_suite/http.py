"""Adapter for a running Pierre API.

Posts each user message to POST {url}/api/pierre, reads the SSE stream and turns
it into a trace. It fills only what the API really exposes:

  always          stream, response
  if present      agent_used, requires_approval, tools (from tools_used)
  with a trace    everything else (see docs/trace-contract.md)

If the final event carries a "trace" object, its keys are taken as given. That
is how production reports what it did (queries, plan gate, UI elements) rather
than only what it said. Without it, checks on those fields are reported as
unobservable, not as passes.

Steps that are not user messages (inbound replies, the overdue sweep) and the
final state snapshot cannot be driven or read over this endpoint, so they are
unobservable too. Fixtures are not seeded: point this at a tenant that already
matches cases/_fixtures.toml.

Tokens: PIERRE_SESSION_TOKEN, or PIERRE_SESSION_TOKEN_<COMPANY> per tenant.
"""
from __future__ import annotations

import json
import os
import urllib.request

VISIBLE = ("response", "error", "hint")


def parse_sse(body: str) -> list[dict]:
    events = []
    for line in body.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def agent_key(name: str) -> str:
    """'Customer Service Agent' and 'customer_service' both become 'customer_service'."""
    return "_".join(name.lower().removesuffix(" agent").replace("-", " ").split())


def trace_from_events(events: list[dict]) -> dict:
    trace: dict = {"stream": [{"type": e["type"], "content": str(e.get("content", ""))}
                              for e in events if "type" in e and "content" in e]}
    final = next((e for e in reversed(events) if "agent_used" in e or e.get("type") == "done"), {})
    visible = [e["content"] for e in trace["stream"] if e["type"] in VISIBLE and e["content"]]
    trace["response"] = final.get("response") or "\n".join(visible)
    if final.get("response") and not visible:
        trace["stream"].append({"type": "response", "content": final["response"]})
    if "agent_used" in final:
        trace["agent_used"] = agent_key(final["agent_used"])
    if "requires_approval" in final:
        trace["requires_approval"] = bool(final["requires_approval"])
    if "tools_used" in final:
        trace["tools"] = [{"name": name, "executed": True, "effect": "unknown", "approved": False}
                          for name in final["tools_used"]]
    trace.update(final.get("trace") or {})
    return trace


class HttpPierre:
    def __init__(self, url: str, token: str | None = None, timeout: float = 45) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.name = f"http {self.url}"

    def _token(self, company: str) -> str:
        token = (os.environ.get(f"PIERRE_SESSION_TOKEN_{company.upper()}")
                 or self.token or os.environ.get("PIERRE_SESSION_TOKEN"))
        if not token:
            raise RuntimeError(f"no session token for {company!r}: set PIERRE_SESSION_TOKEN")
        return token

    def reset(self, fixture: dict) -> None:
        pass

    def step(self, step: dict) -> dict:
        if step["kind"] != "message" or not step.get("text", "").strip():
            return {}
        request = urllib.request.Request(
            f"{self.url}/api/pierre",
            data=json.dumps({"message": step["text"], "mode": "fast"}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self._token(step['company'])}"},
            method="POST")
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            body = response.read().decode()
        return trace_from_events(parse_sse(body))

    def snapshot(self) -> None:
        return None
