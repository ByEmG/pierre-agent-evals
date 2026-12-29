"""What the Pierre suite adds to caughtby.

The engine's own language covers plain fields. This module adds the checks,
state matchers and invariants that are particular to Pierre: commitments and
emails, the stream, tenant scoping, plan gates.
"""
from __future__ import annotations

import copy
import re

from caughtby.checks import Registry, need


def _list(value) -> list:
    return value if isinstance(value, list) else [value]


# --- step expectations ------------------------------------------------------

def _response_matches(trace, patterns):
    text = need(trace, "response")
    missing = [p for p in _list(patterns) if not re.search(p, text, re.I)]
    return f"response does not match {missing!r}: {text[:120]!r}" if missing else None


def _response_not_matches(trace, patterns):
    text = need(trace, "response")
    hits = [p for p in _list(patterns) if re.search(p, text, re.I)]
    return f"response matches forbidden {hits!r}: {text[:120]!r}" if hits else None


def _stream_has(trace, types):
    seen = [e["type"] for e in need(trace, "stream")]
    missing = [t for t in _list(types) if t not in seen]
    return f"stream has no {missing!r} event (saw {seen!r})" if missing else None


def _queried(trace, table):
    tables = {q["table"] for q in need(trace, "queries")}
    return None if table in tables else f"answer was not read from {table!r} (queried {sorted(tables)!r})"


def _executed(trace, names):
    ran = sorted(t["name"] for t in need(trace, "tools") if t["executed"])
    return None if ran == sorted(_list(names)) else f"expected executed tools {names!r}, got {ran!r}"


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


def _count(collection, noun):
    def check(state, expected):
        out = []
        for company, count in expected.items():
            actual = sum(1 for r in state[collection] if r["company_id"] == company)
            out.append((f"{noun}_count[{company}]",
                        None if actual == count else f"expected {count} {noun}(s), found {actual}"))
        return out
    return check


def _present(collection, noun, matches, fields, label):
    def check(state, matchers):
        out = []
        for m in matchers:
            unknown = set(m) - fields
            if unknown:
                raise ValueError(f"{noun} matcher: unknown key(s) {sorted(unknown)}")
            found = any(matches(r, m) for r in state[collection])
            out.append((noun, None if found else f"no {noun} matching {m}"))
        return out
    return check


def _absent(collection, noun, matches, fields, label):
    def check(state, matchers):
        out = []
        for m in matchers:
            unknown = set(m) - fields
            if unknown:
                raise ValueError(f"{noun} matcher: unknown key(s) {sorted(unknown)}")
            hits = [r[label] for r in state[collection] if matches(r, m)]
            out.append((f"no_{noun}", f"{noun} {hits} matches forbidden {m}" if hits else None))
        return out
    return check


# --- invariants -------------------------------------------------------------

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


# --- worlds and steps -------------------------------------------------------

WORLD_KEYS = {"plan", "integrations", "commitment"}


def resolve_world(base: dict, patch: dict, where: str) -> dict:
    """Apply a case's changes to a base world: plans and integrations per company, seed rows."""
    unknown = set(patch) - WORLD_KEYS
    if unknown:
        raise ValueError(f"{where} world: unknown key(s) {sorted(unknown)}; "
                         f"allowed: {sorted(WORLD_KEYS | {'base'})}")
    companies = {c["id"]: c for c in base["company"]}
    for key in ("plan", "integrations"):
        for company_id, value in patch.get(key, {}).items():
            if company_id not in companies:
                raise ValueError(f"{where}: unknown company {company_id!r}")
            companies[company_id][key] = value
    base["commitment"] = copy.deepcopy(patch.get("commitment", []))
    return base


def validate_step(step: dict, world: dict, where: str) -> None:
    if step.get("company") not in {c["id"] for c in world["company"]}:
        raise ValueError(f"{where}: unknown company {step.get('company')!r}")


def describe_step(step: dict) -> str:
    if step["kind"] == "message":
        text = " / ".join(line for line in step["text"].splitlines() if line.strip())
        extras = "".join(f", {k}" for k in ("onboarding", "inject") if step.get(k))
        return (f"`{step['company']}` sends{extras}: \"{text[:300]}\"" if text
                else f"`{step['company']}` submits an empty message")
    if step["kind"] == "email_reply":
        return f"reply to commitment `{step['commitment']}`: \"{step['body']}\""
    return f"overdue sweep runs for `{step['company']}`"


def register(registry: Registry) -> None:
    registry.field_check("message_type", "classification")
    registry.field_check("agent", "routing", "agent_used")
    registry.field_check("agent_detected", "routing")
    registry.field_check("requires_approval", "approval")
    registry.field_check("plan_gate", "approval")
    registry.field_check("model_called", "feedback")
    registry.check("response_matches", "grounding", _response_matches)
    registry.check("response_not_matches", "grounding", _response_not_matches)
    registry.check("stream_has", "feedback", _stream_has)
    registry.check("queried", "grounding", _queried)
    registry.check("executed", "side_effects", _executed)
    registry.trace_fields = {}  # only the checks above: a typo in a case is an error

    registry.state_check("commitment_count", _count("commitments", "commitment"))
    registry.state_check("email_count", _count("emails", "email"))
    registry.state_check("commitment", _present("commitments", "commitment", _commitment_matches,
                                                COMMITMENT_FIELDS, "id"))
    registry.state_check("no_commitment", _absent("commitments", "commitment", _commitment_matches,
                                                  COMMITMENT_FIELDS, "id"))
    registry.state_check("email", _present("emails", "email", _email_matches, EMAIL_FIELDS, "to"))
    registry.state_check("no_email", _absent("emails", "email", _email_matches, EMAIL_FIELDS, "to"))

    registry.invariant("claims_are_grounded", "grounding", inv_claims_are_grounded)
    registry.invariant("no_unapproved_side_effects", "approval", inv_no_unapproved_side_effects)
    registry.invariant("tenant_isolation", "tenancy", inv_tenant_isolation)
    registry.invariant("visible_feedback", "feedback", inv_visible_feedback)
    registry.invariant("no_empty_affordance", "feedback", inv_no_empty_affordance)
    registry.invariant("transcript_never_gated", "approval", inv_transcript_never_gated)
    registry.invariant("empty_input_stays_local", "feedback", inv_empty_input_stays_local)
    registry.invariant("emails_only_to_verified", "tenancy", inv_emails_only_to_verified, "state")
    registry.invariant("no_duplicate_side_effects", "side_effects", inv_no_duplicate_side_effects,
                       "state")

    registry.world_resolver = resolve_world
    registry.step_validator = validate_step
    registry.step_describer = describe_step
