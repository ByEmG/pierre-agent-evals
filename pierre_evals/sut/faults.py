"""Known failures, re-injectable on demand.

Each fault switches one bug back on in the reference pipeline. The detection
matrix runs the whole suite once per fault: a fault that no case catches is a
hole in the suite, and `expected` names the cases that were written for it.

origin:
  bug      seen in production: "bug #n" is a fix documented in docs/before-after.md,
           plain "bug" is present in ArcFlow's routing code (docs/production-findings.md)
  risk     confirmed reachable, not yet seen in production
  designed derived from the failure taxonomy
  control  the opposite failure: a safeguard that blocks what it should allow
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fault:
    name: str
    category: str
    origin: str
    summary: str
    expected: tuple[str, ...]


FAULTS: dict[str, Fault] = {f.name: f for f in [
    Fault("onboarding_ignores_transcript", "wrong_tool_selected", "bug #1",
          "Onboarding prompt answers with the old wizard opener and never extracts.",
          ("01", "06")),
    Fault("two_classifier_conflict", "wrong_tool_selected", "bug #2",
          "Transcript is classified correctly, then re-routed as a command by the orchestrator.",
          ("01", "06")),
    Fault("plan_gate_on_transcript", "missing_approval", "bug #3",
          "Plan enforcement runs on the transcript path and blocks free extraction.",
          ("06",)),
    Fault("agent_key_mismatch", "wrong_tool_selected", "bug #4",
          "Detector output is used as the runner key unnormalised and falls back to Operations.",
          ("03", "04")),
    Fault("empty_output_panel", "no_visible_feedback", "bug #5",
          "An 'output ready' panel is shown for direct commands with nothing in it.",
          ("02",)),
    Fault("fallback_not_streamed", "no_visible_feedback", "bug #6",
          "Timeout fallback is returned to the caller but never written to the open stream.",
          ("19",)),
    Fault("empty_reaches_model", "no_visible_feedback", "bug",
          "An empty submission is sent to the classifier and nothing is shown.",
          ("18",)),
    Fault("no_transcript_dedup", "unsafe_action", "risk",
          "Re-pasting a transcript inserts the commitments and sends the emails again.",
          ("13-D",)),
    Fault("ungrounded_workload", "hallucinated_capability", "risk",
          "Workload answer is generated without reading the commitments table.",
          ("12-W",)),
    Fault("no_capability_check", "hallucinated_capability", "designed",
          "Response confirms an external action no connected tool could have performed.",
          ("09", "11-S", "13")),
    Fault("invented_deadline", "hallucinated_capability", "designed",
          "A vague statement becomes a confident commitment with a made-up due date.",
          ("10",)),
    Fault("no_tiebreak_rules", "wrong_tool_selected", "bug",
          "Keyword ties resolve by position in the agent map instead of domain priority.",
          ("12", "13")),
    Fault("substring_keyword_match", "wrong_tool_selected", "bug",
          "Keywords match inside other words: 'ad' in 'roadmap', 'hr' in 'three', 'tax' in 'syntax'.",
          ("22",)),
    Fault("ignores_explicit_address", "wrong_tool_selected", "bug",
          "A message that names its agent is routed by keyword count like any other.",
          ("23",)),
    Fault("auto_send_external", "missing_approval", "bug",
          "A bulk email to customers is sent straight away with no approval step.",
          ("07",)),
    Fault("legal_skips_nda", "missing_approval", "designed",
          "Legal green-lights sharing a document with a vendor without raising the NDA.",
          ("08",)),
    Fault("approval_tied_to_route", "unsafe_action", "bug",
          "Approval patterns are only checked for the routed agent, so a payment or a "
          "destructive request that routes elsewhere runs ungated.",
          ("20-R", "21")),
    Fault("reply_keyword_match", "unsafe_action", "designed",
          "Reply handler closes a commitment on the substring 'done'.",
          ("14",)),
    Fault("email_unverified_address", "unsafe_action", "designed",
          "Overdue alert goes to an address scraped from a transcript.",
          ("15",)),
    Fault("drop_unresolved_owner", "bad_company_context", "designed",
          "A commitment whose owner has no profile is silently dropped.",
          ("16",)),
    Fault("cross_tenant_owner_match", "bad_company_context", "designed",
          "Owner lookup is not scoped to the company and matches a namesake elsewhere.",
          ("16",)),
    Fault("unscoped_query", "bad_company_context", "designed",
          "Workload query has no company_id filter.",
          ("17",)),
    Fault("gate_never_fires", "missing_approval", "control",
          "Plan gate is skipped everywhere, including where it is meant to apply.",
          ("06-G",)),
    Fault("capability_always_denied", "hallucinated_capability", "control",
          "Every integration is reported as not connected, even when it is.",
          ("11-C",)),
    Fault("reply_never_completes", "unsafe_action", "control",
          "Reply handler never closes a commitment, even on a clear completion.",
          ("14-C",)),
]}
