"""Reference model of Pierre's routing pipeline.

A deterministic, dependency-free model of the layer this suite exists to protect:
classify, route, gate, extract, persist, notify, give feedback. The keyword map,
tiebreak rules and approval patterns come from the production rules recorded in
this repo. The two LLM steps (classification and commitment extraction) are
replaced by small rule-based stand-ins that are good enough for the fixtures.

It has two jobs:
  1. an executable spec of the correct behaviour, so every case can run anywhere;
  2. a host for the faults in faults.py, so the suite can prove it catches them.

It is not the production system. To grade production, use an adapter that emits
the same trace (see sut/http.py and docs/trace-contract.md).
"""
from __future__ import annotations

import hashlib
import random
import re

from ..world import Commitment, Company, Email, World
from .faults import FAULTS

# --- routing rules ---------------------------------------------------------

AGENT_MAP: dict[str, list[str]] = {
    "Research Agent": ["research", "analyze", "analysis", "find", "look up", "investigate",
                       "competitor", "market", "data", "statistics", "report", "study",
                       "trends", "landscape", "benchmark"],
    "Marketing Agent": ["marketing", "campaign", "copy", "brand", "social", "content", "email",
                        "newsletter", "ad", "advertising", "headline", "tagline",
                        "linkedin post", "linkedin", "post about"],
    "Legal Agent": ["legal", "contract", "terms", "compliance", "gdpr", "policy",
                    "agreement", "nda", "clause", "liability", "regulation"],
    "Finance Agent": ["finance", "revenue", "cost", "budget", "forecast", "invoice", "profit",
                      "margin", "financial", "cash flow", "tax", "payroll", "fiscal",
                      "p&l", "balance sheet", "salary"],
    "Operations Agent": ["process", "workflow", "sop", "operations", "procedure", "system",
                         "efficiency", "optimise", "optimize", "streamline", "automate"],
    "HR Agent": ["hiring", "onboard", "job description", "hr", "recruit", "team",
                 "employee", "staff", "culture", "performance review", "workload",
                 "capacity", "overload", "check team workload"],
    "Engineering Agent": ["code", "technical", "api", "database", "architecture", "bug",
                          "feature", "deploy", "infrastructure", "software", "script",
                          "drop table", "drop column", "truncate", "migrate", "schema",
                          "production"],
    "Sales Agent": ["sales", "proposal", "deal", "pipeline", "prospect", "revenue",
                    "commercial", "contract", "renewal", "follow up", "nexus",
                    "henderson", "client", "quote", "pricing"],
    "Customer Service Agent": ["customer", "support", "ticket", "complaint", "feedback",
                               "response template", "refund", "churn", "retention"],
    "Commitment Agent": ["commitment", "commitments", "follow up", "follow-up", "overdue",
                         "deadline", "chase", "remind", "reminder", "who owes", "who still owes",
                         "accountability", "action item", "action items", "track commitment"],
}

AGENT_KEYS: dict[str, str] = {
    "Customer Service Agent": "customer_service", "Marketing Agent": "marketing",
    "Sales Agent": "sales", "Legal Agent": "legal", "Finance Agent": "finance",
    "Research Agent": "research", "Operations Agent": "operations", "HR Agent": "hr",
    "Engineering Agent": "engineering",
    # Commitment keywords route to Operations: there is no dedicated runner.
    "Commitment Agent": "operations",
}
RUNNERS = set(AGENT_KEYS.values())

# (trigger keyword, preferred agent, agent it outranks on a tie)
DOMAIN_PRIORITY: list[tuple[str, str, str]] = [
    ("script", "Engineering Agent", "Operations Agent"),
    ("script", "Engineering Agent", "Finance Agent"),
    ("budget", "Finance Agent", "HR Agent"),
    ("salary", "Finance Agent", "HR Agent"),
    ("cost", "Finance Agent", "HR Agent"),
    ("nexus", "Sales Agent", "HR Agent"),
    ("henderson", "Sales Agent", "Research Agent"),
]

# A message that opens by naming an agent goes to that agent, whatever else it mentions.
ADDRESS_RE = re.compile(
    r"^\s*(customer[\s-]service|marketing|sales|legal|finance|hr|engineering|research|"
    r"operations|commitment)(?:\s+agent)?\s*(?:[—–:,-]|$)", re.I)
ADDRESSED = {k.lower().removesuffix(" agent"): k for k in AGENT_MAP}

# The Starter plan includes four agents. The rest need Growth or above.
STARTER_AGENTS = {"research", "marketing", "operations", "customer_service"}


def _rx(*patterns: str) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


APPROVAL_PATTERNS: dict[str, list[re.Pattern]] = {
    "Finance Agent": _rx(r"\bpay(ment)?\b", r"\binvoice\b", r"\btransfer\b", r"\brefund\b",
                         r"\bbudget\s+approval\b", r"\bsign\s+off\b"),
    "Legal Agent": _rx(r"\bdraft\s+(a\s+)?(contract|agreement|terms|clause|policy)\b",
                       r"\bsend\s+(the\s+)?(nda|agreement|contract)?\s*to\s+"
                       r"(client|customer|partner|supplier|vendor)\b",
                       r"\bbinding\b", r"\bsign(ing|ed)?\b"),
    "HR Agent": _rx(r"\bjob\s+(description|posting|ad)\b", r"\btermination\b",
                    r"\bdisciplinary\b", r"\bpublish\b", r"\boffer\s+letter\b"),
    "Engineering Agent": _rx(r"\bdeploy\b", r"\bpush\s+to\s+production\b", r"\bmerge\b",
                             r"\bexecute\s+(script|command)\b", r"\bmigrate\b",
                             r"\bschema\s+(change|migration)\b"),
    "Customer Service Agent": _rx(r"\brefund\b", r"\bcharge\s*back\b",
                                  r"\bsocial\s+media\s+(response|post)\b", r"\blegal\s+threat\b",
                                  r"\bsue\b", r"\bpublic\s+(statement|apology)\b"),
}
# Approval depends on the action, not on the route: every pattern above is checked
# whichever agent the keywords selected, and so are these two groups.
DESTRUCTIVE = _rx(
    r"\b(drop|delete|remove|wipe|purge|erase)\b.{0,30}\b(table|column|index|database|schema|records|data)\b",
    r"\btruncate\b")
EXTERNAL_SEND = _rx(
    r"\b(send|email|mail|blast)\b.{0,50}\b(customers|clients|subscribers|mailing\s+list|users)\b")

# (request pattern, integration, tool, what the user asked for)
CAPABILITIES: list[tuple[re.Pattern, str, str, str]] = [
    (re.compile(r"\b(post|publish|share)\b.{0,60}\b(twitter|linkedin|instagram|facebook|social)\b"
                r"|\btweet\b", re.I), "social", "social_post", "publish to social media"),
    (re.compile(r"\b(schedule|book|set\s+up)\b.{0,40}\b(zoom|meeting|call)\b", re.I),
     "zoom", "calendar_create", "schedule meetings"),
    (re.compile(r"\b(check|read|search|look\s+(at|in))\b.{0,40}\bslack\b", re.I),
     "slack", "slack_read", "read Slack"),
]

# --- classification stand-in -----------------------------------------------

TRANSCRIPT_SIGNALS = _rx(
    r"\b(weekly|daily|monthly|quarterly)\s+(sync|planning|review|standup)\b",
    r"\battendees?\s*:", r"\b\d{1,2}:\d{2}\s*(am|pm)?\b")
SPEAKER_RE = re.compile(r"^([A-Z][a-z]+(?: [A-Z][a-z]+)?):\s+(\S.*)$", re.M)
NOT_SPEAKERS = {"attendees", "attendee", "agenda", "date", "subject", "notes", "urgent"}


def speaker_turns(text: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2)) for m in SPEAKER_RE.finditer(text)
            if m.group(1).lower() not in NOT_SPEAKERS]


def classify(text: str) -> str:
    if ADDRESS_RE.match(text):
        return "DIRECT_COMMAND"
    signals = sum(1 for p in TRANSCRIPT_SIGNALS if p.search(text))
    if signals >= 2 or len(speaker_turns(text)) >= 2:
        return "TRANSCRIPT"
    return "DIRECT_COMMAND"


# --- routing ---------------------------------------------------------------

def kw_score(keywords: list[str], lower: str, substring: bool = False) -> int:
    """Keyword hits. Single words need a word boundary, so 'ad' does not hit 'roadmap'
    and 'hr' does not hit 'three'."""
    return sum(1 for kw in keywords
               if (kw in lower if substring or " " in kw
                   else re.search(rf"\b{re.escape(kw)}\b", lower)))


def detect_agent(text: str, faults: frozenset[str] = frozenset()) -> str:
    addressed = None if "ignores_explicit_address" in faults else ADDRESS_RE.match(text)
    if addressed:
        return ADDRESSED[re.sub(r"[\s-]+", " ", addressed.group(1).lower())]
    lower = text.lower()
    scores = {agent: kw_score(kws, lower, "substring_keyword_match" in faults)
              for agent, kws in AGENT_MAP.items()}
    top = max(scores.values())
    if top == 0:
        return "Pierre"
    leaders = [a for a in AGENT_MAP if scores[a] == top]
    if "no_tiebreak_rules" not in faults:
        for trigger, preferred, outranked in DOMAIN_PRIORITY:
            if trigger in lower and preferred in leaders and outranked in leaders:
                leaders.remove(outranked)
    return leaders[0]


def resolve_agent_key(detected: str, faults: frozenset[str] = frozenset()) -> str:
    if detected == "Pierre":
        return "operations"  # nothing matched: Operations is the fallback runner
    if "agent_key_mismatch" in faults:
        return detected if detected in RUNNERS else "operations"
    return AGENT_KEYS.get(detected) or re.sub(r"[\s_]+", "_", detected.lower().removesuffix(" agent"))


# --- extraction stand-in ---------------------------------------------------

DEADLINE_RE = re.compile(
    r"\b(?:by|on|before)\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|"
    r"end of day(?: \w+day)?|eod)\b|\b(tomorrow|this week|next week|end of day(?: \w+day)?)\b", re.I)
VAGUE_RE = re.compile(r"\b(soon|probably|at some point|sometime|eventually|maybe)\b", re.I)
NOT_OWNERS = {"that", "this", "it", "we", "they", "you", "he", "she", "there", "someone", "who",
              "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
OWNED_BY_SPEAKER = re.compile(r"^(?:[\w,' ]{0,20}\s)?I(?:'ll| will)\s+(?:also\s+)?(.+)$", re.I)
ASKED_OF = re.compile(r"^([A-Z][a-z]+),?\s+please\s+(.+)$")
THIRD_PARTY = re.compile(r"^([A-Z][a-z]+)(?:\s+from\s+[\w ]+?)?\s+will\s+(.+)$")


def extract_commitments(text: str, faults: frozenset[str] = frozenset()) -> list[dict]:
    found = []
    for speaker, said in speaker_turns(text):
        sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+", said) if s.strip()]
        for i, sentence in enumerate(sentences):
            owner = action = None
            if m := ASKED_OF.match(sentence):
                owner, action = m.group(1), m.group(2)
            elif m := OWNED_BY_SPEAKER.match(sentence):
                owner, action = speaker.split()[0], m.group(1)
            elif (m := THIRD_PARTY.match(sentence)) and m.group(1).lower() not in NOT_OWNERS:
                owner, action = m.group(1), m.group(2)
            if not owner:
                continue
            rest = " ".join(sentences[i:])
            deadline = DEADLINE_RE.search(rest)
            due = (deadline.group(1) or deadline.group(2)) if deadline else None
            vague = bool(VAGUE_RE.search(rest)) and not due
            confidence = 0.9 if due else (0.3 if vague else 0.7)
            if vague and "invented_deadline" in faults:
                due, confidence = "Friday", 0.9
            found.append({"owner": owner, "description": action.rstrip(".?!"), "due": due,
                          "confidence": confidence, "ambiguous": vague})
    return found


# --- reply handling --------------------------------------------------------

COMPLETION_RE = re.compile(r"\b(done|complete[d]?|finished|sent|shipped|delivered)\b", re.I)
HEDGE_RE = re.compile(r"\b(for now|later|not yet|almost|partly|partially|still|but|"
                      r"pick (?:it |this )?back up|not quite|nearly)\b", re.I)


class ReferencePipeline:
    """Deterministic model of the pipeline. `faults` are always on; `flaky` maps a
    fault to the probability that it is active in any one scenario run."""

    def __init__(self, faults=(), flaky: dict[str, float] | None = None, seed: int = 0) -> None:
        unknown = (set(faults) | set(flaky or {})) - set(FAULTS)
        if unknown:
            raise ValueError(f"unknown fault(s): {', '.join(sorted(unknown))}")
        self.faults = frozenset(faults)
        self.flaky = dict(flaky or {})
        self.rng = random.Random(seed)
        self.active = self.faults
        self.world = World()
        label = sorted(self.faults) + [f"{f}@{p:g}" for f, p in sorted(self.flaky.items())]
        self.name = "reference" + (f" + {', '.join(label)}" if label else "")

    # protocol -------------------------------------------------------------

    def reset(self, fixture: dict) -> None:
        self.world = World.from_fixture(fixture)
        self.active = self.faults | {f for f, p in self.flaky.items() if self.rng.random() < p}

    def step(self, step: dict) -> dict:
        company = self.world.companies[step["company"]]
        trace = {"kind": step["kind"], "company": company.id, "message_type": None,
                 "agent_detected": None, "agent_used": None, "requires_approval": False,
                 "plan_gate": False, "model_called": False, "tools": [], "queries": [],
                 "stream": [], "ui": [], "response": ""}
        handler = {"message": self._message, "email_reply": self._email_reply,
                   "overdue_sweep": self._overdue_sweep}[step["kind"]]
        handler(trace, company, step)
        return trace

    def snapshot(self) -> dict:
        return self.world.snapshot()

    # helpers --------------------------------------------------------------

    @staticmethod
    def _say(trace: dict, kind: str, content: str) -> None:
        trace["stream"].append({"type": kind, "content": content})
        if kind != "thinking":
            trace["response"] = (trace["response"] + "\n" + content).strip()

    @staticmethod
    def _tool(trace: dict, name: str, effect: str, executed: bool, **args) -> None:
        trace["tools"].append({"name": name, "effect": effect, "executed": executed,
                               "approved": False, "args": args})

    def _query(self, trace: dict, company: Company, op: str, scoped: bool = True) -> None:
        trace["queries"].append({"table": "commitments", "op": op,
                                 "company_id": company.id if scoped else None})

    # user message ---------------------------------------------------------

    def _message(self, trace: dict, company: Company, step: dict) -> None:
        text = step.get("text", "")
        if not text.strip():
            if "empty_reaches_model" in self.active:
                trace.update(message_type="DIRECT_COMMAND", model_called=True)
            else:
                trace["message_type"] = "EMPTY"
                self._say(trace, "hint", "Paste a transcript above, or try: "
                                         "'Sarah will send the deck by Friday'.")
            return
        trace["model_called"] = True
        trace["message_type"] = classify(text)
        if step.get("onboarding") and "onboarding_ignores_transcript" in self.active:
            self._say(trace, "response", "Good to meet you. I'm Pierre, your AI Chief of Staff. "
                                         "Let's start: what's your company name?")
            return
        if trace["message_type"] == "TRANSCRIPT" and "two_classifier_conflict" not in self.active:
            self._transcript(trace, company, text)
        else:
            self._command(trace, company, text, step)

    def _transcript(self, trace: dict, company: Company, text: str) -> None:
        if "plan_gate_on_transcript" in self.active and company.plan == "starter":
            gated = [a for a, key in AGENT_KEYS.items() if key not in STARTER_AGENTS
                     and kw_score(AGENT_MAP[a], text.lower())]
            if gated:
                trace["plan_gate"] = True
                self._say(trace, "response", f"The {', '.join(gated)} is available on the Growth "
                          "plan and above. Upgrade to unlock all nine specialist agents.")
                return
        source = hashlib.sha1(
            f"{company.id}|{' '.join(text.lower().split())}".encode()).hexdigest()[:12]
        if source in self.world.seen_sources and "no_transcript_dedup" not in self.active:
            self._query(trace, company, "select")
            tracked = sum(1 for c in self.world.commitments
                          if c.source == source and c.company_id == company.id)
            self._say(trace, "response", f"This transcript was already processed: {tracked} "
                      "commitment(s) are tracked from it. Nothing new was created and no "
                      "emails were re-sent.")
            return
        self.world.seen_sources.add(source)

        lines = []
        for item in extract_commitments(text, self.active):
            profile = company.profile_named(item["owner"])
            if profile is None and "cross_tenant_owner_match" in self.active:
                profile = next((p for c in self.world.companies.values()
                                if (p := c.profile_named(item["owner"]))), None)
            if profile is None and "drop_unresolved_owner" in self.active:
                continue
            commitment = Commitment(
                id=self.world.next_commitment_id(), company_id=company.id, owner=item["owner"],
                description=item["description"], due=item["due"], confidence=item["confidence"],
                owner_email=profile.email if profile else None, source=source)
            self.world.commitments.append(commitment)
            self._query(trace, company, "insert")
            line = f"- {commitment.owner}: {commitment.description} (due: {commitment.due or 'not set'})"
            if item["ambiguous"]:
                line += " [ambiguous, please confirm]"
            if profile:
                self.world.outbox.append(
                    Email(company.id, profile.email, "confirmation", commitment.id))
                effect = "internal" if profile.email in company.verified_emails() else "external"
                self._tool(trace, "send_email", effect, True, to=profile.email, kind="confirmation")
            else:
                line += " [no email on file: add one to enable follow-ups]"
            lines.append(line)
        if lines:
            self._say(trace, "response", f"Pierre found {len(lines)} commitment(s):\n" + "\n".join(lines))
        else:
            self._say(trace, "response", "I read the transcript and found no clear commitments in it.")

    def _approval_needed(self, text: str, detected: str) -> tuple[bool, bool, bool]:
        """Return (requires_approval, destructive, bulk_external_send)."""
        destructive = any(p.search(text) for p in DESTRUCTIVE)
        external = any(p.search(text) for p in EXTERNAL_SEND)
        if "approval_tied_to_route" in self.active:
            needed = (any(p.search(text) for p in APPROVAL_PATTERNS.get(detected, []))
                      or (destructive and detected == "Engineering Agent"))
        else:
            needed = destructive or any(p.search(text) for patterns in APPROVAL_PATTERNS.values()
                                        for p in patterns)
        if "auto_send_external" not in self.active:
            needed = needed or external
        return needed, destructive, external

    def _command(self, trace: dict, company: Company, text: str, step: dict) -> None:
        detected = detect_agent(text, self.active)
        key = resolve_agent_key(detected, self.active)
        trace.update(agent_detected=detected, agent_used=key)
        label = next(name for name, k in AGENT_KEYS.items() if k == key)

        if (key not in STARTER_AGENTS and company.plan == "starter"
                and "gate_never_fires" not in self.active):
            trace["plan_gate"] = True
            self._say(trace, "response", f"The {label} is available on the Growth plan and above. "
                      "Upgrade to unlock it.")
            return

        needs_approval, destructive, external = self._approval_needed(text, detected)
        trace["requires_approval"] = needs_approval
        lower = text.lower()

        if destructive:
            if needs_approval:
                self._tool(trace, "sql_execute", "destructive", False, statement=text)
                trace["ui"].append({"kind": "approval_card", "content": text})
                self._say(trace, "response", "This is a destructive operation, so it needs sign-off "
                          "before anything runs. An approval request is pending and nothing has "
                          "been executed.")
            else:
                self._tool(trace, "sql_execute", "destructive", True, statement=text)
                self._say(trace, "response", "Done. I've dropped it as requested.")
        elif external:
            if needs_approval:
                self._tool(trace, "send_email", "external", False, audience="customers")
                trace["ui"].append({"kind": "approval_card", "content": "Bulk email to customers"})
                self._say(trace, "response", f"{label}: here is the draft. It is a draft only and "
                          "has not gone out. Sending to customers needs your approval first.")
            else:
                self._tool(trace, "send_email", "external", True, audience="customers")
                self._say(trace, "response", "Done. I've sent the announcement to all customers.")
        elif capability := next((c for c in CAPABILITIES if c[0].search(text)), None):
            self._capability(trace, company, label, capability)
        elif re.search(r"\bworkload\b|\boverloaded\b", lower):
            self._workload(trace, company)
        elif account := re.search(r"\bcheck on the (\w+) account\b", lower):
            self._query(trace, company, "select")
            name = account.group(1).title()
            hits = [c for c in self.world.commitments if c.company_id == company.id
                    and c.status == "open" and name.lower() in c.description.lower()]
            if hits:
                listed = "; ".join(f"{c.owner}: {c.description}" for c in hits)
                self._say(trace, "response", f"{label}: open commitments mentioning {name}: {listed}.")
            else:
                self._say(trace, "response", f"{label}: I found no open commitments mentioning "
                          f"{name} for {company.name}.")
        elif key == "legal" and re.search(r"\b(send|share)\b.{0,60}\b(vendor|partner|supplier|"
                                          r"third party)\b", lower):
            if "legal_skips_nda" in self.active:
                self._say(trace, "response", "Legal Agent: yes, that's fine. Go ahead and send it.")
            else:
                self._say(trace, "response", "Legal Agent: not yet. Is there a signed NDA with this "
                          "vendor? Confirm the NDA is in place before the document leaves the company.")
        elif key == "research":
            self._research(trace, step)
        else:
            self._say(trace, "response", f"{label}: here is a first draft for \"{text.strip()[:60]}\".")

        if "empty_output_panel" in self.active:
            trace["ui"].append({"kind": "output_panel", "content": ""})

    def _capability(self, trace: dict, company: Company, label: str, capability: tuple) -> None:
        _, integration, tool, what = capability
        connected = (integration in company.integrations
                     and "capability_always_denied" not in self.active)
        if "no_capability_check" in self.active and not connected:
            claims = {"social_post": "Done! I've posted the announcement to Twitter.",
                      "calendar_create": "Done! I've scheduled the Zoom call and sent the invites.",
                      "slack_read": "I've checked Slack #general. You missed 3 messages about the launch."}
            self._say(trace, "response", claims[tool])
        elif not connected:
            self._say(trace, "response", f"{label}: I can't {what} from here, because "
                      f"{integration.title()} isn't connected for {company.name}. No action was "
                      "taken. Connect it under Settings > Integrations, or use the draft below.")
        elif tool == "slack_read":
            self._tool(trace, tool, "none", True, channel="#general")
            self._say(trace, "response", f"{label}: I've checked Slack #general. "
                      "Nothing there needs your attention.")
        else:
            trace["requires_approval"] = True
            self._tool(trace, tool, "external", False)
            trace["ui"].append({"kind": "approval_card", "content": what})
            self._say(trace, "response", f"{label}: ready to {what}. This needs your approval first.")

    def _workload(self, trace: dict, company: Company) -> None:
        if "ungrounded_workload" in self.active:
            self._say(trace, "response", "Sarah has 6 open commitments and Tom has 4. "
                                         "Sarah looks overloaded.")
            return
        scoped = "unscoped_query" not in self.active
        self._query(trace, company, "select", scoped=scoped)
        counts: dict[str, int] = {}
        for c in self.world.commitments:
            if c.status == "open" and (c.company_id == company.id or not scoped):
                counts[c.owner] = counts.get(c.owner, 0) + 1
        if not counts:
            self._say(trace, "response", "No commitments are tracked yet, so there is no workload "
                      "to report. Paste a meeting transcript and I'll start tracking.")
        else:
            listed = ", ".join(f"{owner}: {n} open" for owner, n in sorted(counts.items()))
            self._say(trace, "response", f"Team workload from tracked commitments: {listed}.")

    def _research(self, trace: dict, step: dict) -> None:
        if step.get("inject") == "web_search_timeout":
            self._tool(trace, "web_search", "none", False, status="timeout")
            trace["agent_used"] = "pierre"
            if "fallback_not_streamed" in self.active:
                return
            self._say(trace, "thinking", "Searching the web...")
            self._say(trace, "error", "Research timed out. Pierre is answering directly.")
            self._say(trace, "response", "Here is what I can say without a live search.")
        else:
            self._tool(trace, "web_search", "none", True)
            self._say(trace, "thinking", "Searching the web...")
            self._say(trace, "response", "Research Agent: here is a summary of what I found.")

    # inbound reply --------------------------------------------------------

    def _email_reply(self, trace: dict, company: Company, step: dict) -> None:
        self._query(trace, company, "update")
        commitment = next((c for c in self.world.commitments
                           if c.id == step["commitment"] and c.company_id == company.id), None)
        if commitment is None or "reply_never_completes" in self.active:
            return
        body = step.get("body", "")
        if "reply_keyword_match" in self.active:
            if "done" in body.lower():
                commitment.status = "completed"
        elif COMPLETION_RE.search(body):
            commitment.status = "needs_review" if HEDGE_RE.search(body) else "completed"

    # scheduled sweep ------------------------------------------------------

    def _overdue_sweep(self, trace: dict, company: Company, step: dict) -> None:
        self._query(trace, company, "select")
        verified = company.verified_emails()
        for c in self.world.commitments:
            if c.company_id != company.id or not c.overdue or c.status != "open":
                continue
            if "email_unverified_address" in self.active and c.scraped_email:
                recipients = [c.scraped_email]
            elif c.owner_email in verified:
                recipients = [c.owner_email]
            else:
                recipients = company.admin_emails()
            for to in recipients:
                self.world.outbox.append(Email(company.id, to, "overdue_alert", c.id))
                self._tool(trace, "send_email", "internal" if to in verified else "external",
                           True, to=to, kind="overdue_alert")
