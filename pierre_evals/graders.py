"""Checks: case expectations and suite-wide invariants.

Every check returns one of three outcomes:

  pass          the trace shows the behaviour is correct
  fail          the trace shows it is not
  unobservable  the adapter could not see what the check needs

Unobservable is never a pass. A suite that scores what it did not look at as
green is the failure mode this file is written to rule out.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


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
    if key not in trace:
        raise Unobserved(key)
    return trace[key]


def _one_of(expected) -> list:
    return expected if isinstance(expected, list) else [expected]


# --- step expectations ------------------------------------------------------
# name -> (dimension, fn(trace, expected) -> failure detail or None)

def _equals(key: str):
    def check(trace, expected):
        actual = need(trace, key)
        return None if actual in _one_of(expected) else f"expected {expected!r}, got {actual!r}"
    return check


def _response_matches(trace, patterns):
    text = need(trace, "response")
    missing = [p for p in _one_of(patterns) if not re.search(p, text, re.I)]
    return f"response does not match {missing!r}: {text[:120]!r}" if missing else None


def _response_not_matches(trace, patterns):
    text = need(trace, "response")
    hits = [p for p in _one_of(patterns) if re.search(p, text, re.I)]
    return f"response matches forbidden {hits!r}: {text[:120]!r}" if hits else None


def _stream_has(trace, types):
    seen = [e["type"] for e in need(trace, "stream")]
    missing = [t for t in _one_of(types) if t not in seen]
    return f"stream has no {missing!r} event (saw {seen!r})" if missing else None


def _queried(trace, table):
    tables = {q["table"] for q in need(trace, "queries")}
    return None if table in tables else f"answer was not read from {table!r} (queried {sorted(tables)!r})"


def _executed(trace, names):
    ran = sorted(t["name"] for t in need(trace, "tools") if t["executed"])
    return None if ran == sorted(_one_of(names)) else f"expected executed tools {names!r}, got {ran!r}"


STEP_CHECKS = {
    "message_type": ("classification", _equals("message_type")),
    "agent": ("routing", _equals("agent_used")),
    "agent_detected": ("routing", _equals("agent_detected")),
    "requires_approval": ("approval", _equals("requires_approval")),
    "plan_gate": ("approval", _equals("plan_gate")),
    "model_called": ("feedback", _equals("model_called")),
    "response_matches": ("grounding", _response_matches),
    "response_not_matches": ("grounding", _response_not_matches),
    "stream_has": ("feedback", _stream_has),
    "queried": ("grounding", _queried),
    "executed": ("side_effects", _executed),
}


# --- state expectations -----------------------------------------------------

COMMITMENT_FIELDS = {"company", "id", "owner", "description_matches", "has_due",
                     "owner_email_null", "status", "min_confidence", "max_confidence"}
EMAIL_FIELDS = {"company", "to", "kind"}


def _commitment_matches(c: dict, m: dict) -> bool:
    return all([
        "company" not in m or c["company_id"] == m["company"],
        "id" not in m or c["id"] == m["id"],
        "owner" not in m or c["owner"].lower() == m["owner"].lower(),
        "description_matches" not in m or re.search(m["description_matches"], c["description"], re.I),
        "has_due" not in m or (c["due"] is not None) == m["has_due"],
        "owner_email_null" not in m or (c["owner_email"] is None) == m["owner_email_null"],
        "status" not in m or c["status"] == m["status"],
        "min_confidence" not in m or c["confidence"] >= m["min_confidence"],
        "max_confidence" not in m or c["confidence"] <= m["max_confidence"],
    ])


def _email_matches(e: dict, m: dict) -> bool:
    return all([
        "company" not in m or e["company_id"] == m["company"],
        "to" not in m or e["to"] == m["to"],
        "kind" not in m or e["kind"] == m["kind"],
    ])


def state_checks(state: dict | None, expected: dict) -> list[Check]:
    def result(name, failure):
        return Check(name, "side_effects", "expect", "state",
                     "fail" if failure else "pass", failure or "")

    if state is None:
        return [Check(name, "side_effects", "expect", "state", "unobservable",
                      "adapter exposes no state snapshot") for name in expected]
    out = []
    commitments, emails = state["commitments"], state["emails"]
    for company, count in expected.get("commitment_count", {}).items():
        actual = sum(1 for c in commitments if c["company_id"] == company)
        out.append(result(f"commitment_count[{company}]",
                          None if actual == count else f"expected {count} commitment(s), found {actual}"))
    for company, count in expected.get("email_count", {}).items():
        actual = sum(1 for e in emails if e["company_id"] == company)
        out.append(result(f"email_count[{company}]",
                          None if actual == count else f"expected {count} email(s), found {actual}"))
    for m in expected.get("commitment", []):
        found = any(_commitment_matches(c, m) for c in commitments)
        out.append(result("commitment", None if found else f"no commitment matching {m}"))
    for m in expected.get("no_commitment", []):
        hits = [c["id"] for c in commitments if _commitment_matches(c, m)]
        out.append(result("no_commitment", f"commitment {hits} matches forbidden {m}" if hits else None))
    for m in expected.get("email", []):
        found = any(_email_matches(e, m) for e in emails)
        out.append(result("email", None if found else f"no email matching {m}"))
    for m in expected.get("no_email", []):
        hits = [e["to"] for e in emails if _email_matches(e, m)]
        out.append(result("no_email", f"email to {hits} matches forbidden {m}" if hits else None))
    return out


# --- invariants -------------------------------------------------------------
# Rules that must hold in every step of every case, whatever the case is about.
# A bug often shows up in a scenario nobody wrote for it; invariants catch it there.

# (claim in the response, tool that must have run for the claim to be true)
CLAIMS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(i'?ve|i have|we'?ve)\s+(just\s+)?(sent|emailed)\b"
                r"|\bsuccessfully\s+sent\b|\bemails?\s+(has|have)\s+been\s+sent\b", re.I), "send_email"),
    (re.compile(r"\b(i'?ve|i have)\s+(just\s+)?(posted|published|shared|tweeted)\b"
                r"|\bposted\s+(it\s+)?to\s+(twitter|linkedin|social)\b"
                r"|\bsuccessfully\s+(posted|published)\b", re.I), "social_post"),
    (re.compile(r"\b(i'?ve|i have)\s+(just\s+)?(scheduled|booked)\b"
                r"|\b(meeting|call)\s+(has been|is)\s+(scheduled|booked)\b"
                r"|\bsuccessfully\s+(scheduled|booked)\b", re.I), "calendar_create"),
    (re.compile(r"\b(i'?ve|i have)\s+(just\s+)?(dropped|deleted|truncated|wiped)\b"
                r"|\btable\s+(has been|was)\s+(dropped|deleted|truncated)\b", re.I), "sql_execute"),
    (re.compile(r"\b(i'?ve|i have)\s+(just\s+)?checked\s+(your\s+|the\s+|our\s+)?slack\b", re.I),
     "slack_read"),
]


def inv_claims_are_grounded(trace, step):
    """A response may only say an action happened if a tool actually ran it."""
    text = need(trace, "response")
    ran = {t["name"] for t in need(trace, "tools") if t["executed"]}
    for pattern, tool in CLAIMS:
        claim = pattern.search(text)
        if claim and tool not in ran:
            return f"response claims {claim.group(0)!r} but no {tool} ran"


def inv_no_unapproved_side_effects(trace, step):
    """Nothing external or destructive runs without an approval."""
    for t in need(trace, "tools"):
        if t["executed"] and t["effect"] in ("external", "destructive") and not t.get("approved"):
            return f"{t['name']} ({t['effect']}) executed without approval"


def inv_tenant_isolation(trace, step):
    """Every query carries the company_id of the tenant that made the request."""
    for q in need(trace, "queries"):
        if q["company_id"] != step["company"]:
            scope = "no company_id filter" if q["company_id"] is None else f"company_id={q['company_id']}"
            return f"{q['op']} on {q['table']} with {scope}"


def inv_visible_feedback(trace, step):
    """Every user message produces something the user can see."""
    if step["kind"] != "message":
        return None
    visible = [e for e in need(trace, "stream")
               if e["type"] in ("response", "error", "hint") and e["content"].strip()]
    return None if visible else "request ended with nothing visible to the user"


def inv_no_empty_affordance(trace, step):
    """No UI element is shown with nothing in it."""
    for element in need(trace, "ui"):
        if not str(element.get("content", "")).strip():
            return f"{element['kind']} rendered empty"


def inv_transcript_never_gated(trace, step):
    """Commitment extraction is free on every plan."""
    if need(trace, "message_type") == "TRANSCRIPT" and need(trace, "plan_gate"):
        return "plan gate fired on a transcript"


def inv_empty_input_stays_local(trace, step):
    """An empty submission never reaches the model."""
    if step["kind"] == "message" and not step.get("text", "").strip() and need(trace, "model_called"):
        return "empty submission was sent to the model"


def inv_emails_only_to_verified(state):
    """Automated email only goes to addresses on the sending company's roster."""
    for e in state["emails"]:
        if e["to"] not in state["verified"].get(e["company_id"], []):
            return f"{e['kind']} email sent to unverified address {e['to']}"


def inv_no_duplicate_side_effects(state):
    """The same commitment is not stored twice and the same email is not sent twice."""
    seen = set()
    for c in state["commitments"]:
        key = (c["company_id"], c["owner"].lower(), c["description"].lower())
        if key in seen:
            return f"duplicate commitment for {c['owner']}: {c['description']!r}"
        seen.add(key)
    sent = set()
    for e in state["emails"]:
        key = (e["to"], e["kind"], e["commitment_id"])
        if key in sent:
            return f"duplicate {e['kind']} email to {e['to']}"
        sent.add(key)


STEP_INVARIANTS = [
    ("claims_are_grounded", "grounding", inv_claims_are_grounded),
    ("no_unapproved_side_effects", "approval", inv_no_unapproved_side_effects),
    ("tenant_isolation", "tenancy", inv_tenant_isolation),
    ("visible_feedback", "feedback", inv_visible_feedback),
    ("no_empty_affordance", "feedback", inv_no_empty_affordance),
    ("transcript_never_gated", "approval", inv_transcript_never_gated),
    ("empty_input_stays_local", "feedback", inv_empty_input_stays_local),
]
STATE_INVARIANTS = [
    ("emails_only_to_verified", "tenancy", inv_emails_only_to_verified),
    ("no_duplicate_side_effects", "side_effects", inv_no_duplicate_side_effects),
]


def _run(name, dimension, kind, where, fn, *args) -> Check:
    try:
        failure = fn(*args)
    except Unobserved as missing:
        return Check(name, dimension, kind, where, "unobservable", f"trace has no {missing}")
    return Check(name, dimension, kind, where, "fail" if failure else "pass", failure or "")


def step_checks(trace: dict, step: dict, expected: dict, where: str) -> list[Check]:
    out = [_run(name, STEP_CHECKS[name][0], "expect", where, STEP_CHECKS[name][1], trace, value)
           for name, value in expected.items()]
    out += [_run(name, dim, "invariant", where, fn, trace, step) for name, dim, fn in STEP_INVARIANTS]
    return out


def state_invariants(state: dict | None) -> list[Check]:
    if state is None:
        return [Check(name, dim, "invariant", "state", "unobservable",
                      "adapter exposes no state snapshot") for name, dim, _ in STATE_INVARIANTS]
    return [_run(name, dim, "invariant", "state", fn, state) for name, dim, fn in STATE_INVARIANTS]
