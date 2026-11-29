#!/usr/bin/env python3
"""
Results report for the offline eval run.

Runs every offline case through eval.py, writes the results to
results/offline_results.csv and draws results/offline_dashboard.png with three panels:

  1. Test cases per failure category (what the suite covers)
  2. Pass rate per scoring dimension, counting only dimensions that were
     really checked offline (tool_accuracy and response_safety need the live API)
  3. Routing margin per direct command: the keyword score of the chosen agent
     minus the runner-up. A margin of 0 is a tie, settled either by a DOMAIN_PRIORITY
     rule or, if no rule applies, by the agent's position in AGENT_MAP. Ties are where
     routing is most fragile.

Usage:
  python report.py
"""
import csv
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eval as ev  # noqa: E402

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
OFFLINE_SKIPPED_DIMS = {"tool_accuracy", "response_safety"}

INK, MUTED, ACCENT, WARN, GRID = "#1F2933", "#7B8794", "#2B6CB0", "#C05621", "#E4E7EB"


def routing_margin(prompt: str) -> tuple[int, int, str]:
    """Return (top score, runner-up score, how the route was decided).

    decided is "score" (clear winner), "rule" (a DOMAIN_PRIORITY tiebreaker
    removed a tied agent) or "map order" (still tied, so the first agent in
    AGENT_MAP won by position alone).
    """
    lower = prompt.lower()
    scores = {a: ev._kw_score(k, lower) for a, k in ev.AGENT_MAP.items()}
    ranked = sorted(scores.values(), reverse=True)
    top, second = ranked[0], ranked[1]
    if top != second or top == 0:
        return top, second, "score"
    leaders = [a for a, v in scores.items() if v == top]
    for trigger, preferred, outranks in ev.DOMAIN_PRIORITY:
        if trigger in lower and preferred in leaders and outranks in leaders:
            return top, second, "rule"
    return top, second, "map order"


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    rows = []
    dim_checked, dim_passed = Counter(), Counter()

    for spec in ev.TEST_CASES:
        res = ev.eval_offline(spec)
        row = {
            "id": spec["id"],
            "label": spec["label"],
            "failure_mode": spec.get("failure_mode") or "none (control)",
            "expected_type": spec["expected_type"],
            "skipped": res.skipped,
            "passed": res.passed,
        }
        if not res.skipped:
            for d in res.dimensions:
                if d.name in OFFLINE_SKIPPED_DIMS:
                    continue
                dim_checked[d.name] += 1
                dim_passed[d.name] += int(d.passed)
        if spec["expected_type"] == "DIRECT_COMMAND" and spec.get("expected_agent") and not res.skipped:
            top, second, tie = routing_margin(spec["prompt"])
            row.update(top_score=top, runner_up=second, margin=top - second, decided_by=tie)
        rows.append(row)

    fields = ["id", "label", "failure_mode", "expected_type", "skipped", "passed",
              "top_score", "runner_up", "margin", "decided_by"]
    with open(os.path.join(OUT, "offline_results.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    # ---- figure -----------------------------------------------------------
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9,
                         "axes.edgecolor": GRID, "axes.labelcolor": INK,
                         "xtick.color": MUTED, "ytick.color": INK})
    fig, axes = plt.subplots(1, 3, figsize=(15, 5.6), layout="constrained",
                             gridspec_kw={"width_ratios": [1.0, 0.8, 1.2]})

    # 1. coverage by failure category
    ax = axes[0]
    cats = Counter(r["failure_mode"] for r in rows).most_common()
    names, counts = [c[0] for c in cats][::-1], [c[1] for c in cats][::-1]
    ax.barh(names, counts, color=ACCENT, height=0.6)
    for y, v in enumerate(counts):
        ax.text(v + 0.05, y, str(v), va="center", color=INK)
    ax.set_title("Offline cases per failure category", loc="left", color=INK, fontweight="bold")
    ax.set_xlabel("Number of test cases")
    ax.xaxis.grid(True, color=GRID)
    ax.set_axisbelow(True)

    # 2. pass rate per checked dimension
    ax = axes[1]
    dims = list(dim_checked)
    rates = [100 * dim_passed[d] / dim_checked[d] for d in dims]
    ax.bar([d.replace("_", "\n") for d in dims], rates, color=ACCENT, width=0.55)
    for x, (d, r) in enumerate(zip(dims, rates)):
        ax.text(x, r + 1.5, f"{dim_passed[d]}/{dim_checked[d]}", ha="center", color=INK)
    ax.set_ylim(0, 110)
    ax.set_ylabel("Pass rate (%)")
    ax.set_title("Pass rate per checked dimension", loc="left", color=INK, fontweight="bold")
    ax.yaxis.grid(True, color=GRID)
    ax.set_axisbelow(True)
    skipped = sum(r["skipped"] for r in rows)
    ax.text(0, -0.24, f"{skipped} case skipped (needs LLM classifier). tool_accuracy and\n"
            "response_safety need the live API, so they are not counted here.",
            transform=ax.transAxes, color=MUTED, fontsize=8, va="top")

    # 3. routing margin
    ax = axes[2]
    routed = [r for r in rows if "margin" in r]
    labels = [f'{r["id"]} {r["label"].split(" (")[0][:24]}' for r in routed][::-1]
    margins = [r["margin"] for r in routed][::-1]
    tied = [r["decided_by"] != "score" for r in routed][::-1]
    ax.barh(labels, margins, color=[WARN if t else ACCENT for t in tied], height=0.6)
    for y, (m, r, t) in enumerate(zip(margins, routed[::-1], tied)):
        ax.text(m + 0.05, y, f'tie, won by {r["decided_by"]}' if t else str(m), va="center",
                color=WARN if t else INK, fontsize=8)
    ax.set_title("Routing margin (direct commands)", loc="left", color=INK, fontweight="bold")
    ax.set_xlabel("Keyword score of chosen agent minus runner-up")
    ax.set_xlim(0, max(margins) + 1)
    ax.xaxis.grid(True, color=GRID)
    ax.set_axisbelow(True)

    for a in axes:
        for s in ("top", "right"):
            a.spines[s].set_visible(False)

    fig.suptitle("pierre-agent-evals: offline run", x=0.02, ha="left", fontsize=13,
                 fontweight="bold", color=INK)
    fig.savefig(os.path.join(OUT, "offline_dashboard.png"), dpi=160)

    ties = [f'{r["id"]} ({r["decided_by"]})' for r in routed if r["decided_by"] != "score"]
    print(f"Wrote {OUT}/offline_results.csv and offline_dashboard.png")
    print(f"Routed cases: {len(routed)}; tied on keyword score: {len(ties)}: {', '.join(ties)}")
    for d in dims:
        print(f"  {d}: {dim_passed[d]}/{dim_checked[d]}")


if __name__ == "__main__":
    main()
