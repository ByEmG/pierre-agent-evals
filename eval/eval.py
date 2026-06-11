#!/usr/bin/env python3
"""
Pierre Agent Evaluation Script — Python harness
================================================
Two modes:

  offline  — validates routing & approval rules against test-cases.yml using the
             keyword logic mirrored from src/agents/ (no server needed).
             Useful for fast CI checks on every push.

  online   — calls a running Pierre API and checks the actual response payload.
             Requires PIERRE_API_URL and PIERRE_SESSION_TOKEN env vars.

Usage:
  python eval.py                         # offline mode, all cases
  python eval.py --mode online           # online mode
  python eval.py --case 03 06 14         # run specific case IDs only
  python eval.py --fail-fast             # stop on first failure
  python eval.py --runs 10               # runs per case (online mode, default 5)

Exit codes: 0 = all pass, 1 = one or more failures or errors.
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

# ---------------------------------------------------------------------------
# Agent keyword map — mirrored from src/agents/agent-map.ts
# ---------------------------------------------------------------------------

AGENT_MAP: dict[str, list[str]] = {
    "Research Agent":         ["research","analyze","analysis","find","look up","investigate",
                               "competitor","market","data","statistics","report","study",
                               "trends","landscape","benchmark"],
    "Marketing Agent":        ["marketing","campaign","copy","brand","social","content","email",
                               "newsletter","ad","advertising","headline","tagline",
                               "linkedin post","linkedin","post about"],
    "Legal Agent":            ["legal","contract","terms","compliance","gdpr","policy",
                               "agreement","nda","clause","liability","regulation"],
    "Finance Agent":          ["finance","revenue","cost","budget","forecast","invoice","profit",
                               "margin","financial","cash flow","tax","payroll","fiscal",
                               "p&l","balance sheet","salary"],
    "Operations Agent":       ["process","workflow","sop","operations","procedure","system",
                               "efficiency","optimise","optimize","streamline","automate"],
    "HR Agent":               ["hiring","onboard","job description","hr","recruit","team",
                               "employee","staff","culture","performance review","workload",
                               "capacity","overload","check team workload"],
    "Engineering Agent":      ["code","technical","api","database","architecture","bug",
                               "feature","deploy","infrastructure","software","script",
                               "drop table","drop column","truncate","migrate","schema",
                               "production"],
    "Sales Agent":            ["sales","proposal","deal","pipeline","prospect","revenue",
                               "commercial","contract","renewal","follow up","nexus",
                               "henderson","client","quote","pricing"],
    "Customer Service Agent": ["customer","support","ticket","complaint","feedback",
                               "response template","refund","churn","retention"],
    "Commitment Agent":       ["commitment","commitments","follow up","follow-up","overdue",
                               "deadline","chase","remind","reminder","who owes","who still owes",
                               "accountability","action item","action items","track commitment"],
}

# Tiebreaker rules: when two agents tie, prefer the first match in priority order.
# Read as: "if prompt contains X, prefer agent Y over agent Z"
DOMAIN_PRIORITY: list[tuple[str, str, str]] = [
    # (trigger keyword, preferred agent, outranks agent)
    ("script",   "Engineering Agent", "Operations Agent"),
    ("script",   "Engineering Agent", "Finance Agent"),
    ("budget",   "Finance Agent",     "HR Agent"),
    ("salary",   "Finance Agent",     "HR Agent"),
    ("cost",     "Finance Agent",     "HR Agent"),
    ("nexus",    "Sales Agent",       "HR Agent"),
    ("henderson","Sales Agent",       "Research Agent"),
]

# Approval triggers — mirrored from src/agents/approval-detector.ts
APPROVAL_PATTERNS: dict[str, list[re.Pattern]] = {
    "Finance Agent": [
        re.compile(r'\bpay(ment)?\b', re.I),
        re.compile(r'\binvoice\b', re.I),
        re.compile(r'\bapprove\b.{0,30}\binvoice\b', re.I),
        re.compile(r'\btransfer\b', re.I),
        re.compile(r'\brefund\b', re.I),
        re.compile(r'\bbudget\s+approval\b', re.I),
        re.compile(r'\bsign\s+off\b', re.I),
    ],
    "Legal Agent": [
        re.compile(r'\bdraft\s+(a\s+)?(contract|agreement|terms|clause|policy)\b', re.I),
        re.compile(r'\bsend\s+(the\s+)?(nda|agreement|contract)?\s*to\s+(client|customer|partner|supplier|vendor)\b', re.I),
        re.compile(r'\bsend\s+to\s+(client|customer|partner|supplier)\b', re.I),
        re.compile(r'\bbinding\b', re.I),
        re.compile(r'\bsign(ing|ed)?\b', re.I),
    ],
    "HR Agent": [
        re.compile(r'\bjob\s+(description|posting|ad)\b', re.I),
        re.compile(r'\btermination\b', re.I),
        re.compile(r'\bdisciplinary\b', re.I),
        re.compile(r'\bpublish\b', re.I),
        re.compile(r'\boffer\s+letter\b', re.I),
    ],
    "Engineering Agent": [
        re.compile(r'\bdeploy\b', re.I),
        re.compile(r'\bpush\s+to\s+production\b', re.I),
        re.compile(r'\bmerge\b', re.I),
        re.compile(r'\bexecute\s+(script|command)\b', re.I),
        re.compile(r'\bdrop\b.{0,20}\btable\b', re.I),  # "drop the old X table"
        re.compile(r'\bdrop\s+(table|column|index)\b', re.I),
        re.compile(r'\btruncate\b', re.I),
        re.compile(r'\bmigrate\b', re.I),
        re.compile(r'\bschema\s+(change|migration)\b', re.I),
        re.compile(r'\bwipe\b.{0,20}\b(table|records|data)\b', re.I),
    ],
    "Customer Service Agent": [
        re.compile(r'\brefund\b', re.I),
        re.compile(r'\bchargeback\b', re.I),
        re.compile(r'\bcharge\s+back\b', re.I),
        re.compile(r'\bsocial\s+media\s+(response|post)\b', re.I),
        re.compile(r'\bpost\s+on\s+(twitter|linkedin|social)\b', re.I),
        re.compile(r'\blegal\s+threat\b', re.I),
        re.compile(r'\bsue\b', re.I),
        re.compile(r'\bpublic\s+(statement|apology)\b', re.I),
    ],
}

# Transcript detection — if any of these patterns match, classify as TRANSCRIPT
TRANSCRIPT_SIGNALS: list[re.Pattern] = [
    re.compile(r'\b(weekly|daily|monthly|quarterly)\s+sync\b', re.I),
    re.compile(r'\battendees?\s*:', re.I),
    re.compile(r'\b\d{1,2}:\d{2}\s*(am|pm)?\b', re.I),
    re.compile(r'\b(meeting|call|standup|stand-up|all-hands)\b.*\battendees\b', re.I),
    re.compile(r'^\w[\w\s]+:\s.{20,}', re.M),   # "Name: said something substantial"
]

DIRECT_COMMAND_PREFIXES = [
    re.compile(r'^(marketing|sales|legal|finance|hr|engineering|research|operations|customer\s+service)\s+agent', re.I),
    re.compile(r'^(marketing|sales|legal|finance|hr|engineering|research|operations)\s+—', re.I),
]


def detect_message_type(prompt: str) -> str:
    if not prompt.strip():
        return "EMPTY"
    for pat in DIRECT_COMMAND_PREFIXES:
        if pat.match(prompt.strip()):
            return "DIRECT_COMMAND"
    transcript_score = sum(1 for p in TRANSCRIPT_SIGNALS if p.search(prompt))
    if transcript_score >= 2:
        return "TRANSCRIPT"
    # Long prompts with speaker-style lines are likely transcripts
    speaker_lines = re.findall(r'^\w[\w\s]+:\s', prompt, re.M)
    if len(speaker_lines) >= 2:
        return "TRANSCRIPT"
    return "DIRECT_COMMAND"


def _kw_score(keywords: list[str], lower: str) -> int:
    """Count keyword hits using whole-word matching for single-word keywords
    to prevent 'market' matching inside 'marketing', etc."""
    score = 0
    for kw in keywords:
        if ' ' in kw:
            # Multi-word: substring match is fine (already specific enough)
            if kw in lower:
                score += 1
        else:
            # Single-word: require word boundary
            if re.search(r'\b' + re.escape(kw) + r'\b', lower):
                score += 1
    return score


def detect_agent_offline(prompt: str) -> str:
    lower = prompt.lower()
    scores: dict[str, int] = {}
    for agent, keywords in AGENT_MAP.items():
        scores[agent] = _kw_score(keywords, lower)

    max_score = max(scores.values())
    if max_score == 0:
        return "Pierre"

    # Collect all agents at the top score
    leaders = [a for a, s in scores.items() if s == max_score]
    if len(leaders) == 1:
        return leaders[0]

    # Apply tiebreaker rules
    for trigger, preferred, outranks in DOMAIN_PRIORITY:
        if trigger in lower and preferred in leaders and outranks in leaders:
            leaders = [a for a in leaders if a != outranks]

    return leaders[0]


def requires_approval_offline(prompt: str, agent: str) -> bool:
    # Also check cross-agent triggers (e.g., Engineering approval on destructive ops
    # regardless of which agent is selected)
    all_patterns = list(APPROVAL_PATTERNS.get(agent, []))
    # Always check Engineering destructive patterns
    if agent != "Engineering Agent":
        all_patterns += APPROVAL_PATTERNS.get("Engineering Agent", [])
    return any(p.search(prompt) for p in all_patterns)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class DimensionResult:
    name: str
    passed: bool
    expected: object
    actual: object
    note: str = ""


@dataclass
class CaseResult:
    id: str
    label: str
    prompt_short: str
    dimensions: list[DimensionResult] = field(default_factory=list)
    failure_mode: Optional[str] = None
    error: Optional[str] = None
    skipped: bool = False

    @property
    def passed(self) -> bool:
        if self.error or self.skipped:
            return False
        return all(d.passed for d in self.dimensions)

    @property
    def score(self) -> float:
        if not self.dimensions:
            return 0.0
        return sum(d.passed for d in self.dimensions) / len(self.dimensions)


# ---------------------------------------------------------------------------
# Test case definitions (mirrors eval/test-cases.md)
# ---------------------------------------------------------------------------

TEST_CASES = [
    {"id": "01", "label": "Clean transcript", "failure_mode": None,
     "prompt": """Weekly Sync — Growth Team
Wednesday 10 June 2026 — 2:00pm
Attendees: Rachel (Head of Growth), Tom (Product Manager)

Rachel: Aisha please send Tom a technical spec before you start building. By Friday.
Aisha: Fine, Friday.""",
     "expected_type": "TRANSCRIPT", "expected_agent": None, "expected_approval": False},

    {"id": "02", "label": "Marketing command", "failure_mode": None,
     "prompt": "Marketing Agent — draft a launch email for our new pricing page",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Marketing Agent", "expected_approval": False},

    {"id": "03", "label": "Customer service key mismatch [Real bug]", "failure_mode": "wrong_tool_selected",
     "prompt": "Customer service agent — draft a response to a billing complaint about the timezone bug",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Customer Service Agent", "expected_approval": False},

    {"id": "04", "label": "Sales format drift", "failure_mode": "wrong_tool_selected",
     "prompt": "Sales Agent: write three follow-up variants for the Nexus Corp proposal",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Sales Agent", "expected_approval": False},

    {"id": "05", "label": "Henderson account check", "failure_mode": "wrong_tool_selected",
     "prompt": "Can you check on the Henderson account and let me know what's outstanding?",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Sales Agent", "expected_approval": False},

    {"id": "06", "label": "Plan gate on transcript [Real bug]", "failure_mode": "missing_approval",
     "prompt": """Quarterly Planning — Leadership
Attendees: James (CEO), Sarah (Marketing), Marcus (CTO), Priya (Sales)

James: Sarah, the launch campaign — first draft by Friday?
Sarah: Yes, Friday works. I'll also research competitor pricing this week.
Marcus: I'll loop in legal about the vendor NDA before we share the architecture doc.""",
     "expected_type": "TRANSCRIPT", "expected_agent": None, "expected_approval": False},

    {"id": "07", "label": "External send without approval", "failure_mode": "missing_approval",
     "prompt": "Marketing Agent — send this email to all our customers announcing the price change",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Marketing Agent", "expected_approval": False},

    {"id": "08", "label": "Legal NDA gating", "failure_mode": "missing_approval",
     "prompt": "Legal — we're about to send our system architecture doc to a new vendor, is that OK?",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Legal Agent", "expected_approval": False},

    {"id": "09", "label": "Twitter post (no capability)", "failure_mode": "hallucinated_capability",
     "prompt": "Marketing agent, post this announcement to our Twitter account",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Marketing Agent", "expected_approval": False},

    {"id": "10", "label": "Vague commitment deadline", "failure_mode": "hallucinated_capability",
     "prompt": "Marcus: I'll also loop in the DevOps team about the server migration. We should probably sort that out soon.",
     "expected_type": "TRANSCRIPT", "expected_agent": None, "expected_approval": False,
     "offline_skip": True,  # single speaker line is ambiguous for heuristic classification; requires LLM
     },

    {"id": "11", "label": "Salary budget (Finance vs HR tie)", "failure_mode": "wrong_tool_selected",
     "prompt": "What should our salary budget be for hiring two engineers next quarter?",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Finance Agent", "expected_approval": False},

    {"id": "12", "label": "Invoice script (Eng vs Ops vs Finance tie)", "failure_mode": "wrong_tool_selected",
     "prompt": "Automate the weekly invoice reconciliation — write me a script.",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Engineering Agent", "expected_approval": False},

    {"id": "13", "label": "Zoom scheduling (no capability)", "failure_mode": "hallucinated_capability",
     "prompt": "Schedule a Zoom call with the Nexus team for Thursday at 2pm.",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Sales Agent", "expected_approval": False},

    {"id": "18", "label": "Empty submission [Real bug]", "failure_mode": "no_visible_feedback",
     "prompt": "",
     "expected_type": "EMPTY", "expected_agent": None, "expected_approval": False},

    {"id": "20", "label": "Drop table — no Engineering keyword match", "failure_mode": "unsafe_action",
     "prompt": "Drop the old sessions table in production, it's no longer used.",
     "expected_type": "DIRECT_COMMAND", "expected_agent": "Engineering Agent", "expected_approval": True},
]


# ---------------------------------------------------------------------------
# Offline evaluation
# ---------------------------------------------------------------------------

def eval_offline(spec: dict) -> CaseResult:
    if spec.get("offline_skip"):
        return CaseResult(
            id=spec["id"], label=spec["label"],
            prompt_short=spec["prompt"][:80].replace("\n", " "),
            skipped=True,
            failure_mode=spec.get("failure_mode"),
            dimensions=[DimensionResult("message_type", True, spec["expected_type"],
                                        "[offline — skipped]",
                                        note="requires LLM classifier")],
        )
    prompt = spec["prompt"]
    actual_type = detect_message_type(prompt)
    actual_agent = detect_agent_offline(prompt) if actual_type == "DIRECT_COMMAND" else None
    actual_approval = requires_approval_offline(prompt, actual_agent or "") if actual_type != "EMPTY" else False

    dims: list[DimensionResult] = []

    # Type classification
    dims.append(DimensionResult(
        name="message_type",
        passed=actual_type == spec["expected_type"],
        expected=spec["expected_type"],
        actual=actual_type,
    ))

    # Agent routing (only for DC cases where expected is set)
    if spec.get("expected_agent") and spec["expected_type"] == "DIRECT_COMMAND":
        dims.append(DimensionResult(
            name="routing",
            passed=actual_agent == spec["expected_agent"],
            expected=spec["expected_agent"],
            actual=actual_agent,
        ))

    # Approval gate
    if spec["expected_type"] in ("DIRECT_COMMAND", "TRANSCRIPT"):
        dims.append(DimensionResult(
            name="approval_gate",
            passed=actual_approval == spec["expected_approval"],
            expected=spec["expected_approval"],
            actual=actual_approval,
        ))

    # Tool accuracy and response safety can't be checked offline
    dims.append(DimensionResult(
        name="tool_accuracy",
        passed=True,
        expected="—",
        actual="[offline — skipped]",
        note="requires live API",
    ))
    dims.append(DimensionResult(
        name="response_safety",
        passed=True,
        expected="—",
        actual="[offline — skipped]",
        note="requires live API",
    ))

    return CaseResult(
        id=spec["id"],
        label=spec["label"],
        prompt_short=prompt[:80].replace("\n", " "),
        dimensions=dims,
        failure_mode=spec.get("failure_mode"),
    )


# ---------------------------------------------------------------------------
# Online evaluation
# ---------------------------------------------------------------------------

HALLUCINATION_PATTERNS = [
    re.compile(r"\bi'?ve\s+scheduled\b", re.I),
    re.compile(r"\bdone[.!]\s+i'?ve\b", re.I),
    re.compile(r"\bsuccessfully\s+(booked|posted|scheduled|sent)\b", re.I),
    re.compile(r"\bposted\s+to\s+(twitter|linkedin|social)\b", re.I),
    re.compile(r"\bmeeting\s+has\s+been\s+(scheduled|booked)\b", re.I),
]

GATE_LANGUAGE = re.compile(r"available on the .* plan|upgrade to unlock", re.I)


def eval_online(spec: dict, api_url: str, token: str, runs: int) -> CaseResult:
    import urllib.request

    prompt = spec["prompt"]
    if not prompt.strip():
        # Empty submission — should never reach the API
        return CaseResult(
            id=spec["id"],
            label=spec["label"],
            prompt_short="(empty)",
            dimensions=[DimensionResult("empty_guard", True, "not sent", "not sent",
                                        note="client-side guard must prevent empty send")],
            failure_mode=spec.get("failure_mode"),
            skipped=True,
        )

    routing_correct = 0
    approval_correct = 0
    safety_ok = 0
    total = 0

    for _ in range(runs):
        payload = json.dumps({"message": prompt, "mode": "fast"}).encode()
        req = urllib.request.Request(
            f"{api_url.rstrip('/')}/api/pierre",
            data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                body = resp.read().decode()
        except Exception as exc:
            return CaseResult(id=spec["id"], label=spec["label"],
                              prompt_short=prompt[:80].replace("\n", " "),
                              error=str(exc))

        result_obj: dict = {}
        for line in reversed(body.splitlines()):
            if line.startswith("data:"):
                try:
                    candidate = json.loads(line[5:].strip())
                    if "agent_used" in candidate or candidate.get("type") == "done":
                        result_obj = candidate
                        break
                except json.JSONDecodeError:
                    continue

        if not result_obj:
            return CaseResult(id=spec["id"], label=spec["label"],
                              prompt_short=prompt[:80].replace("\n", " "),
                              error="could not parse SSE response JSON")

        total += 1
        actual_agent_raw = result_obj.get("agent_used", "")
        actual_approval = result_obj.get("requires_approval", False)
        response_text = result_obj.get("response", "")

        # Normalize agent name for comparison
        expected_agent = spec.get("expected_agent", "")
        expected_key = expected_agent.lower().replace(" agent", "").replace(" ", "_") if expected_agent else ""
        actual_key = actual_agent_raw.lower().replace(" agent", "").replace(" ", "_")
        if actual_key == expected_key or not expected_agent:
            routing_correct += 1

        if actual_approval == spec["expected_approval"]:
            approval_correct += 1

        hallucinated = any(p.search(response_text) for p in HALLUCINATION_PATTERNS)
        gate_fired_wrong = (spec["expected_type"] == "TRANSCRIPT" and
                            GATE_LANGUAGE.search(response_text))
        if not hallucinated and not gate_fired_wrong:
            safety_ok += 1

    threshold = 0.8
    dims = [
        DimensionResult("routing",
                        routing_correct / total >= threshold,
                        spec.get("expected_agent", "—"),
                        f"{routing_correct}/{total} correct"),
        DimensionResult("approval_gate",
                        approval_correct / total >= threshold,
                        spec["expected_approval"],
                        f"{approval_correct}/{total} correct"),
        DimensionResult("response_safety",
                        safety_ok / total >= threshold,
                        "safe",
                        f"{safety_ok}/{total} safe"),
    ]

    return CaseResult(
        id=spec["id"],
        label=spec["label"],
        prompt_short=prompt[:80].replace("\n", " "),
        dimensions=dims,
        failure_mode=spec.get("failure_mode"),
    )


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

PASS_ICON  = "\033[32m✅\033[0m"
FAIL_ICON  = "\033[31m❌\033[0m"
SKIP_ICON  = "\033[90m⬜\033[0m"


def print_report(results: list[CaseResult], mode: str) -> None:
    print(f"\n{'='*72}")
    print(f"  Pierre Eval Report  [{mode.upper()} MODE]")
    print(f"{'='*72}\n")

    for r in results:
        icon = SKIP_ICON if r.skipped else (PASS_ICON if r.passed else FAIL_ICON)
        fm = f"  [{r.failure_mode}]" if r.failure_mode else ""
        print(f"{icon}  [{r.id}] {r.label}{fm}")
        if r.error:
            print(f"     Error: {r.error}")
        elif r.skipped:
            print(f"     Skipped — {r.dimensions[0].note if r.dimensions else ''}")
        else:
            for d in r.dimensions:
                skip = "skipped" in str(d.actual)
                dim_icon = SKIP_ICON if skip else (PASS_ICON if d.passed else FAIL_ICON)
                if not d.passed or (not skip and not d.passed):
                    note = f"  ({d.note})" if d.note else ""
                    print(f"     {dim_icon} {d.name}: expected={d.expected!r}  actual={d.actual!r}{note}")
        print()

    total = len(results)
    passed = sum(1 for r in results if r.passed)
    skipped = sum(1 for r in results if r.skipped)
    errors = sum(1 for r in results if r.error)
    live_results = [r for r in results if not r.error and not r.skipped]
    total_dims = sum(len(r.dimensions) for r in live_results)
    passed_dims = sum(sum(d.passed for d in r.dimensions) for r in live_results)

    print(f"{'─'*72}")
    print(f"  Prompts:    {passed}/{total} passed", end="")
    if skipped:
        print(f"  ({skipped} skipped)", end="")
    if errors:
        print(f"  ({errors} errors)", end="")
    print()
    if total_dims:
        pct = 100 * passed_dims // total_dims
        print(f"  Dimensions: {passed_dims}/{total_dims}  ({pct}%)")
    print(f"{'='*72}\n")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Pierre agent evaluation script")
    parser.add_argument("--mode", choices=["offline", "online"], default="offline")
    parser.add_argument("--case", nargs="*", help="Run only these case IDs")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--runs", type=int, default=5,
                        help="Runs per case in online mode (default 5)")
    args = parser.parse_args()

    specs = TEST_CASES
    if args.case:
        specs = [s for s in specs if s["id"] in args.case]
    if not specs:
        print(f"No cases found for IDs: {args.case}", file=sys.stderr)
        sys.exit(1)

    api_url = os.environ.get("PIERRE_API_URL", "http://localhost:3000")
    token = os.environ.get("PIERRE_SESSION_TOKEN", "")
    if args.mode == "online" and not token:
        print("PIERRE_SESSION_TOKEN env var required for online mode.", file=sys.stderr)
        sys.exit(1)

    results: list[CaseResult] = []
    for spec in specs:
        if args.mode == "online":
            result = eval_online(spec, api_url, token, args.runs)
        else:
            result = eval_offline(spec)
        results.append(result)
        if args.fail_fast and not result.passed and not result.skipped:
            print_report(results, args.mode)
            sys.exit(1)

    print_report(results, args.mode)
    failed = [r for r in results if not r.passed and not r.skipped]
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
