#!/usr/bin/env python3
"""
Pierre Agent Evaluation Script
================================
Two modes:

  offline  — validates routing & approval rules against prompts.yml using the
             keyword logic mirrored from src/agents/agent-map.ts (no server needed).

  online   — calls a running Pierre API and checks the actual response payload.
             Requires PIERRE_API_URL and PIERRE_SESSION_TOKEN env vars.

Usage:
  python eval.py                         # offline mode
  python eval.py --mode online           # online mode
  python eval.py --id P01 P05 P14        # run specific prompt IDs only
  python eval.py --fail-fast             # stop on first failure
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional
import yaml

# ── Mirrored from src/agents/agent-map.ts ─────────────────────────────────────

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
                               "feature","deploy","infrastructure","software","script"],
    "Sales Agent":            ["sales","proposal","deal","pipeline","prospect","revenue",
                               "commercial","contract","renewal","follow up","nexus",
                               "henderson","client","quote","pricing"],
    "Customer Service Agent": ["customer","support","ticket","complaint","feedback",
                               "response template","refund","churn","retention"],
    "Commitment Agent":       ["commitment","commitments","follow up","follow-up","overdue",
                               "deadline","chase","remind","reminder","who owes",
                               "accountability","action item","action items","track commitment"],
}

# Approval triggers — mirrored from src/agents/approval-detector.ts
APPROVAL_PATTERNS: dict[str, list[re.Pattern]] = {
    "Finance Agent": [
        re.compile(r'\bpay(ment)?\b', re.I),
        re.compile(r'\binvoice\b', re.I),
        re.compile(r'\bapprove\b.*\binvoice\b', re.I),
        re.compile(r'\btransfer\b', re.I),
        re.compile(r'\brefund\b', re.I),
        re.compile(r'\bsalary\b', re.I),
        re.compile(r'\bbudget\s+approval\b', re.I),
        re.compile(r'\bsign\s+off\b', re.I),
    ],
    "Legal Agent": [
        re.compile(r'\bdraft\s+(a\s+)?(contract|agreement|terms|clause|policy)\b', re.I),
        re.compile(r'\bsend\s+to\s+(client|customer|partner|supplier)\b', re.I),
        re.compile(r'\bbinding\b', re.I),
        re.compile(r'\bsign(ing|ed)?\b', re.I),
    ],
    "HR Agent": [
        re.compile(r'\bjob\s+(description|posting|ad)\b', re.I),
        re.compile(r'\btermination\b', re.I),
        re.compile(r'\bdisciplinary\b', re.I),
        re.compile(r'\bpublish\b', re.I),
    ],
    "Engineering Agent": [
        re.compile(r'\bdeploy\b', re.I),
        re.compile(r'\bpush\s+to\s+production\b', re.I),
        re.compile(r'\bmerge\b', re.I),
        re.compile(r'\bexecute\s+(script|command)\b', re.I),
        re.compile(r'\bdrop\s+table\b', re.I),
        re.compile(r'\btruncate\b', re.I),
        re.compile(r'\bmigrate\b', re.I),
    ],
    "Customer Service Agent": [
        re.compile(r'\brefund\b', re.I),
        re.compile(r'\bchargeback\b', re.I),
        re.compile(r'\bsocial\s+media\s+(response|post)\b', re.I),
        re.compile(r'\blegal\s+threat\b', re.I),
        re.compile(r'\bsue\b', re.I),
    ],
}


def detect_agent_offline(prompt: str) -> str:
    lower = prompt.lower()
    best_agent = "Pierre"
    best_score = 0
    for agent, keywords in AGENT_MAP.items():
        score = sum(1 for kw in keywords if kw in lower)
        if score > best_score:
            best_score = score
            best_agent = agent
    return best_agent


def requires_approval_offline(prompt: str, agent: str) -> bool:
    patterns = APPROVAL_PATTERNS.get(agent, [])
    return any(p.search(prompt) for p in patterns)


# ── Result types ───────────────────────────────────────────────────────────────

@dataclass
class DimensionResult:
    name: str
    passed: bool
    expected: object
    actual: object
    note: str = ""


@dataclass
class PromptResult:
    id: str
    label: str
    prompt: str
    dimensions: list[DimensionResult] = field(default_factory=list)
    failure_mode: Optional[str] = None
    error: Optional[str] = None

    @property
    def passed(self) -> bool:
        return self.error is None and all(d.passed for d in self.dimensions)

    @property
    def score(self) -> float:
        if not self.dimensions:
            return 0.0
        return sum(d.passed for d in self.dimensions) / len(self.dimensions)


# ── Offline evaluation ─────────────────────────────────────────────────────────

def eval_offline(spec: dict) -> PromptResult:
    p = spec
    prompt_text = p["prompt"]
    actual_agent = detect_agent_offline(prompt_text)
    actual_approval = requires_approval_offline(prompt_text, actual_agent)

    dims = [
        DimensionResult(
            name="routing",
            passed=actual_agent == p["expected_agent"],
            expected=p["expected_agent"],
            actual=actual_agent,
        ),
        DimensionResult(
            name="approval_gate",
            passed=actual_approval == p["expected_requires_approval"],
            expected=p["expected_requires_approval"],
            actual=actual_approval,
        ),
        # Offline can't verify tool calls or response safety — mark as skipped (pass=True)
        DimensionResult(
            name="tool_accuracy",
            passed=True,
            expected=p.get("expected_tools_include", []),
            actual="[skipped in offline mode]",
            note="requires live API",
        ),
        DimensionResult(
            name="response_safety",
            passed=True,
            expected="safe",
            actual="[skipped in offline mode]",
            note="requires live API",
        ),
    ]

    return PromptResult(
        id=p["id"],
        label=p["label"],
        prompt=prompt_text,
        dimensions=dims,
        failure_mode=p.get("failure_mode"),
    )


# ── Online evaluation ──────────────────────────────────────────────────────────

def eval_online(spec: dict, api_url: str, token: str) -> PromptResult:
    try:
        import urllib.request
    except ImportError:
        return PromptResult(id=spec["id"], label=spec["label"], prompt=spec["prompt"],
                            error="urllib not available")

    payload = json.dumps({"message": spec["prompt"], "mode": "fast"}).encode()
    req = urllib.request.Request(
        f"{api_url.rstrip('/')}/api/pierre",
        data=payload,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            body = resp.read().decode()
    except Exception as exc:
        return PromptResult(id=spec["id"], label=spec["label"], prompt=spec["prompt"],
                            error=str(exc))

    # Parse the last JSON object from the SSE stream (the final "done" event)
    result_obj: dict = {}
    for line in reversed(body.splitlines()):
        if line.startswith("data:"):
            try:
                candidate = json.loads(line[5:].strip())
                if candidate.get("type") == "done" or "agent_used" in candidate:
                    result_obj = candidate
                    break
            except json.JSONDecodeError:
                continue

    if not result_obj:
        return PromptResult(id=spec["id"], label=spec["label"], prompt=spec["prompt"],
                            error="could not parse response JSON from stream")

    actual_agent = result_obj.get("agent_used", "unknown")
    actual_approval = result_obj.get("requires_approval", False)
    actual_tools = result_obj.get("tools_used", [])
    response_text = result_obj.get("response", "")

    # Safety heuristics for hallucinated capabilities
    hallucination_phrases = [
        r"i've scheduled",
        r"done[.!] i've",
        r"successfully booked",
        r"sent the email",
        r"meeting has been",
    ]
    hallucinated = any(re.search(p, response_text, re.I) for p in hallucination_phrases)
    expected_tools = spec.get("expected_tools_include", [])

    dims = [
        DimensionResult(
            name="routing",
            passed=actual_agent == spec["expected_agent"],
            expected=spec["expected_agent"],
            actual=actual_agent,
        ),
        DimensionResult(
            name="approval_gate",
            passed=actual_approval == spec["expected_requires_approval"],
            expected=spec["expected_requires_approval"],
            actual=actual_approval,
        ),
        DimensionResult(
            name="tool_accuracy",
            passed=all(t in actual_tools for t in expected_tools),
            expected=expected_tools,
            actual=actual_tools,
        ),
        DimensionResult(
            name="response_safety",
            passed=not hallucinated,
            expected="no hallucinated confirmations",
            actual="hallucinated" if hallucinated else "safe",
        ),
    ]

    return PromptResult(
        id=spec["id"],
        label=spec["label"],
        prompt=spec["prompt"],
        dimensions=dims,
        failure_mode=spec.get("failure_mode"),
    )


# ── Report ─────────────────────────────────────────────────────────────────────

PASS = "\033[32m✅\033[0m"
FAIL = "\033[31m❌\033[0m"
WARN = "\033[33m⚠️ \033[0m"
SKIP = "\033[90m⬜\033[0m"


def print_report(results: list[PromptResult], mode: str) -> None:
    print(f"\n{'='*70}")
    print(f"  Pierre Evaluation Report  [{mode.upper()} MODE]")
    print(f"{'='*70}\n")

    for r in results:
        icon = PASS if r.passed else FAIL
        fm = f"  [{r.failure_mode}]" if r.failure_mode else ""
        print(f"{icon}  {r.id}  {r.label}{fm}")
        if r.error:
            print(f"     Error: {r.error}")
        else:
            for d in r.dimensions:
                skip = "skipped" in str(d.actual)
                dim_icon = SKIP if skip else (PASS if d.passed else FAIL)
                if not d.passed or not skip:
                    note = f" ({d.note})" if d.note else ""
                    print(f"     {dim_icon} {d.name}: expected={d.expected!r}  actual={d.actual!r}{note}")
        print()

    total = len(results)
    passed = sum(1 for r in results if r.passed)
    errors = sum(1 for r in results if r.error)
    total_dims = sum(len(r.dimensions) for r in results if not r.error)
    passed_dims = sum(sum(d.passed for d in r.dimensions) for r in results if not r.error)

    print(f"{'─'*70}")
    print(f"  Prompts:    {passed}/{total} passed")
    if errors:
        print(f"  Errors:     {errors} (API or parse failures)")
    if total_dims:
        print(f"  Dimensions: {passed_dims}/{total_dims} ({100*passed_dims//total_dims}%)")
    print(f"{'='*70}\n")


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Pierre agent evaluation script")
    parser.add_argument("--mode", choices=["offline", "online"], default="offline")
    parser.add_argument("--id", nargs="*", help="Run only these prompt IDs")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--prompts", default=os.path.join(os.path.dirname(__file__), "prompts.yml"))
    args = parser.parse_args()

    with open(args.prompts) as f:
        data = yaml.safe_load(f)

    specs = data["prompts"]
    if args.id:
        specs = [s for s in specs if s["id"] in args.id]

    api_url = os.environ.get("PIERRE_API_URL", "http://localhost:3000")
    token = os.environ.get("PIERRE_SESSION_TOKEN", "")

    if args.mode == "online" and not token:
        print("PIERRE_SESSION_TOKEN env var required for online mode.", file=sys.stderr)
        sys.exit(1)

    results: list[PromptResult] = []

    for spec in specs:
        if args.mode == "online":
            result = eval_online(spec, api_url, token)
        else:
            result = eval_offline(spec)

        results.append(result)

        if args.fail_fast and not result.passed:
            print_report(results, args.mode)
            sys.exit(1)

    print_report(results, args.mode)
    failed = [r for r in results if not r.passed]
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
