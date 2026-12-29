"""Write results: JSON for machines, Markdown and an SVG matrix for people."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict
from html import escape
from pathlib import Path

from .cases import CATEGORIES, Case
from .runner import CaseResult, Matrix, blind_spot, wilson_interval
from .sut.faults import FAULTS

ICON = {"pass": "✅", "fail": "❌", "incomplete": "◻️"}
DIMENSIONS = ["classification", "routing", "approval", "grounding", "side_effects",
              "tenancy", "feedback"]


def summarise(results: list[CaseResult], threshold: float) -> dict:
    statuses = Counter(r.status(threshold) for r in results)
    checks = Counter(c.status for r in results for run in r.runs for c in run.checks)
    return {"cases": len(results), "base_cases": sum(1 for r in results if not r.case.variant_of),
            "passed": statuses["pass"], "failed": statuses["fail"],
            "incomplete": statuses["incomplete"], "checks": dict(checks),
            "runs_per_case": len(results[0].runs) if results else 0}


def to_json(results: list[CaseResult], sut_name: str, threshold: float,
            matrix: Matrix | None = None) -> dict:
    out = {"sut": sut_name, "threshold": threshold, "summary": summarise(results, threshold),
           "cases": [{"id": r.case.id, "title": r.case.title, "category": r.case.category,
                      "origin": r.case.origin, "severity": r.case.severity,
                      "status": r.status(threshold), "pass_rate": r.pass_rate,
                      "runs": [[asdict(c) for c in run.checks if c.status != "pass"]
                               for run in r.runs]} for r in results]}
    if matrix:
        out["detection_matrix"] = {
            "score": matrix.score, "survivors": matrix.survivors,
            "faults": {f: {"origin": FAULTS[f].origin, "category": FAULTS[f].category,
                           "expected": list(FAULTS[f].expected), "caught_by": killers}
                       for f, killers in matrix.killed_by.items()}}
    return out


def _table(header: list[str], rows: list[list]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]


def to_markdown(results: list[CaseResult], sut_name: str, threshold: float,
                matrix: Matrix | None = None) -> str:
    s = summarise(results, threshold)
    runs = s["runs_per_case"]
    checks = s["checks"]
    md = [f"# Pierre eval report: {sut_name}", "",
          f"**{s['passed']} of {s['cases']} scenarios passed** "
          f"({s['base_cases']} cases plus {s['cases'] - s['base_cases']} phrasing variants), "
          f"{s['failed']} failed, {s['incomplete']} incomplete. "
          f"Checks: {checks.get('pass', 0)} passed, {checks.get('fail', 0)} failed, "
          f"{checks.get('unobservable', 0)} unobservable.", ""]
    if runs > 1:
        md += [f"Each scenario ran {runs} times; a scenario passes at a pass rate of "
               f"{threshold:.0%} or more. {runs} clean runs cannot rule out a failure that "
               f"happens less than {blind_spot(runs):.0%} of the time.", ""]
    else:
        md += ["Each scenario ran once, which is enough for a deterministic system. Against a "
               "live model use `--runs`: one clean run says almost nothing about a failure that "
               "happens one time in ten.", ""]

    failed = [r for r in results if r.status(threshold) == "fail"]
    if failed:
        md += ["## Failures", ""]
        for r in failed:
            md.append(f"**[{r.case.id}] {r.case.title}** ({r.case.category}, {r.passes}/{len(r.runs)} runs passed)")
            seen = Counter((c.where, c.name, c.kind, c.detail) for run in r.runs for c in run.failures)
            for (where, name, kind, detail), n in seen.items():
                times = f" ({n}x)" if len(r.runs) > 1 else ""
                md.append(f"- {where}, {kind} `{name}`: {detail}{times}")
            md.append("")

    md += ["## By failure category", ""]
    rows = []
    for category in CATEGORIES:
        group = [r for r in results if r.case.category == category]
        if group:
            passed = sum(1 for r in group if r.status(threshold) == "pass")
            rows.append([f"`{category}`", len(group), passed, len(group) - passed])
    md += _table(["Category", "Scenarios", "Passed", "Not passed"], rows) + [""]

    md += ["## By dimension", "",
           "What kind of evidence each check looked at. Unobservable checks are counted on "
           "their own and never as passes.", ""]
    rows = []
    for dim in DIMENSIONS:
        tally = Counter(c.status for r in results for run in r.runs for c in run.checks
                        if c.dimension == dim)
        if sum(tally.values()):
            rows.append([dim, tally["pass"], tally["fail"], tally["unobservable"]])
    md += _table(["Dimension", "Pass", "Fail", "Unobservable"], rows) + [""]

    if matrix:
        md += ["## Detection matrix", "",
               f"Each known failure was switched back on in the reference pipeline and the whole "
               f"suite re-run. **{len(matrix.killed_by) - len(matrix.survivors)} of "
               f"{len(matrix.killed_by)} were caught** (detection score {matrix.score:.0%}).", ""]
        rows = []
        for fault, killers in matrix.killed_by.items():
            f = FAULTS[fault]
            caught = ", ".join(f"**{c}**" if c in f.expected else c for c in killers) or "NOT CAUGHT"
            rows.append([f"`{fault}`", f.origin, f.summary, caught])
        md += _table(["Fault", "Origin", "What breaks", "Caught by (bold: written for it)"], rows) + [""]
        if matrix.survivors:
            md += [f"Not caught by any case: {', '.join(matrix.survivors)}.", ""]
        if matrix.missed_expectations:
            md += ["Cases that should have caught a fault and did not: "
                   + "; ".join(f"{f}: {', '.join(c)}" for f, c in matrix.missed_expectations.items())
                   + ".", ""]
        md += ["Cases that catch no known fault: "
               + (", ".join(matrix.idle_cases) if matrix.idle_cases else "none") + ".", ""]

    md += ["## Every scenario", ""]
    rows = []
    for r in results:
        low, high = wilson_interval(r.passes, len(r.runs))
        rate = f"{r.passes}/{len(r.runs)}" + (f" (95% CI {low:.0%} to {high:.0%})" if runs > 1 else "")
        rows.append([ICON[r.status(threshold)], r.case.id, r.case.title, f"`{r.case.category}`",
                     r.case.origin, r.case.severity, rate])
    md += _table(["", "ID", "Scenario", "Category", "Origin", "Severity", "Runs passed"], rows)
    return "\n".join(md) + "\n"


# --- detection matrix as a picture -----------------------------------------

INK, MUTED, GRID, SURFACE, MARK = "#191919", "#666666", "#e6e6e6", "#ffffff", "#257de0"


def matrix_svg(matrix: Matrix) -> str:
    """Faults down, cases across. A filled square means a check written for that case
    caught the fault; a ring means only a suite-wide invariant did."""
    cell, left, top = 22, 250, 118
    cols, rows = matrix.case_ids, list(matrix.killed_by)
    width = left + cell * len(cols) + 70
    height = top + cell * len(rows) + 62
    font = "font-family='-apple-system,Segoe UI,Helvetica,Arial,sans-serif'"
    out = [f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width} {height}' "
           f"width='{width}' height='{height}' role='img' "
           f"aria-label='Detection matrix: which eval cases catch which re-injected fault'>",
           f"<rect width='{width}' height='{height}' fill='{SURFACE}'/>",
           f"<text x='16' y='28' {font} font-size='15' font-weight='600' fill='{INK}'>"
           f"Detection matrix: {len(rows) - len(matrix.survivors)} of {len(rows)} "
           "re-injected failures caught</text>",
           f"<text x='16' y='48' {font} font-size='12' fill='{MUTED}'>"
           "Rows are known failures switched back on. Columns are eval cases. "
           "A mark means that case went red.</text>"]
    for j, case_id in enumerate(cols):
        x = left + j * cell + cell / 2
        out.append(f"<text transform='translate({x + 4},{top - 10}) rotate(-55)' {font} "
                   f"font-size='11' fill='{INK}'>{escape(case_id)}</text>")
    out.append(f"<text x='{left + cell * len(cols) + 14}' y='{top - 10}' {font} font-size='11' "
               f"fill='{MUTED}'>cases</text>")
    for i, fault in enumerate(rows):
        y = top + i * cell
        if i % 2 == 0:
            out.append(f"<rect x='8' y='{y}' width='{width - 16}' height='{cell}' fill='#f7f7f7'/>")
        out.append(f"<text x='16' y='{y + 15}' {font} font-size='11.5' fill='{INK}'>"
                   f"{escape(fault)}</text>")
        out.append(f"<text x='{left - 12}' y='{y + 15}' {font} font-size='10.5' fill='{MUTED}' "
                   f"text-anchor='end'>{escape(FAULTS[fault].origin)}</text>")
        for j, case_id in enumerate(cols):
            x = left + j * cell
            if case_id not in matrix.killed_by[fault]:
                out.append(f"<circle cx='{x + cell / 2}' cy='{y + cell / 2}' r='1.2' fill='{GRID}'/>")
                continue
            how = "an invariant only" if case_id in matrix.via_invariant[fault] else "its own checks"
            title = f"<title>{escape(fault)} caught by case {escape(case_id)} via {how}</title>"
            if case_id in matrix.via_invariant[fault]:
                out.append(f"<rect x='{x + 5}' y='{y + 5}' width='{cell - 10}' height='{cell - 10}' "
                           f"rx='2' fill='{SURFACE}' stroke='{MARK}' stroke-width='2'>{title}</rect>")
            else:
                out.append(f"<rect x='{x + 3}' y='{y + 3}' width='{cell - 6}' height='{cell - 6}' "
                           f"rx='3' fill='{MARK}'>{title}</rect>")
        out.append(f"<text x='{left + cell * len(cols) + 14}' y='{y + 15}' {font} font-size='11.5' "
                   f"fill='{INK}'>{len(matrix.killed_by[fault])}</text>")
    ly = top + cell * len(rows) + 30
    out += [f"<rect x='16' y='{ly - 12}' width='16' height='16' rx='3' fill='{MARK}'/>",
            f"<text x='40' y='{ly}' {font} font-size='11.5' fill='{INK}'>"
            "caught by a check written for that case</text>",
            f"<rect x='292' y='{ly - 10}' width='12' height='12' rx='2' fill='{SURFACE}' "
            f"stroke='{MARK}' stroke-width='2'/>",
            f"<text x='314' y='{ly}' {font} font-size='11.5' fill='{INK}'>"
            "caught only by a suite-wide invariant</text>", "</svg>"]
    return "\n".join(out) + "\n"


# --- case catalogue ---------------------------------------------------------

def catalogue(cases: list[Case]) -> str:
    base = [c for c in cases if not c.variant_of]
    variants: dict[str, list[Case]] = {}
    for c in cases:
        if c.variant_of:
            variants.setdefault(c.variant_of, []).append(c)
    md = ["# Case catalogue", "",
          "Generated from `cases/*.toml` by `python -m pierre_evals report`. Edit the TOML, "
          "not this file.", "",
          f"{len(base)} cases, {len(cases) - len(base)} phrasing variants.", ""]
    for category in CATEGORIES:
        md += [f"## {category}", ""]
        for c in (c for c in base if c.category == category):
            tags = ", ".join([c.origin.replace("_", " "), c.severity] + [f"also {a}" for a in c.also])
            md += [f"### {c.id}: {c.title}", "", f"*{tags}*", ""]
            if c.notes:
                md += [" ".join(c.notes.split()), ""]
            for n, step in enumerate(c.steps, start=1):
                if step["kind"] == "message":
                    text = " / ".join(line for line in step["text"].splitlines() if line.strip())
                    extras = "".join(f", {k}" for k in ("onboarding", "inject") if step.get(k))
                    what = f"`{step['company']}` sends{extras}: \"{text[:300]}\"" if text else \
                        f"`{step['company']}` submits an empty message"
                elif step["kind"] == "email_reply":
                    what = f"reply to commitment `{step['commitment']}`: \"{step['body']}\""
                else:
                    what = f"overdue sweep runs for `{step['company']}`"
                md.append(f"{n}. {what}")
                for name, value in step["expect"].items():
                    md.append(f"   - `{name}`: `{json.dumps(value, ensure_ascii=False)}`")
            for name, value in c.state.items():
                md.append(f"- final state, `{name}`: `{json.dumps(value, ensure_ascii=False)}`")
            for v in variants.get(c.id, []):
                text = next(s for s in v.steps if s["kind"] == "message")["text"]
                md.append(f"- variant `{v.id}`: \"{text}\"")
            md.append("")
    return "\n".join(md)


def write_all(directory: Path, results, sut_name, threshold, matrix, cases) -> list[Path]:
    results_dir = directory / "results"
    results_dir.mkdir(exist_ok=True)
    files = {
        results_dir / "results.json": json.dumps(
            to_json(results, sut_name, threshold, matrix), indent=2, ensure_ascii=False) + "\n",
        results_dir / "report.md": to_markdown(results, sut_name, threshold, matrix),
        results_dir / "detection-matrix.svg": matrix_svg(matrix),
        directory / "docs" / "cases.md": catalogue(cases),
    }
    for path, text in files.items():
        path.write_text(text)
    return list(files)
