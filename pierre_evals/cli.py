"""Command line for the Pierre eval suite.

  python -m pierre_evals run                     grade the reference pipeline
  python -m pierre_evals run --fault NAME        re-inject a known bug and watch it get caught
  python -m pierre_evals run --fault NAME@0.1 --runs 30
                                                 the same bug firing 10% of the time
  python -m pierre_evals run --sut http --url http://localhost:3000 --runs 5 --threshold 0.8
                                                 grade a running Pierre API
  python -m pierre_evals run --sut arcflow --arcflow ../ArcFlow
                                                 grade ArcFlow's real routing code
  python -m pierre_evals matrix                  prove every known bug is caught
  python -m pierre_evals report                  regenerate results/ and docs/cases.md
  python -m pierre_evals list                    list cases and faults
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cases import CATEGORIES, load_cases, select
from .report import ICON, summarise, to_json, to_markdown, write_all
from .runner import blind_spot, detection_matrix, run_suite
from .sut.faults import FAULTS
from .sut.reference import ReferencePipeline

ROOT = Path(__file__).resolve().parent.parent


def build_sut(args):
    if args.sut == "http":
        from .sut.http import HttpPierre
        return HttpPierre(args.url)
    if args.sut == "arcflow":
        from .sut.arcflow import ArcflowRouting
        return ArcflowRouting(args.arcflow)
    always, flaky = [], {}
    for spec in args.fault or []:
        name, _, rate = spec.partition("@")
        if rate:
            flaky[name] = float(rate)
        else:
            always.append(name)
    return ReferencePipeline(always, flaky, seed=args.seed)


def cmd_run(args) -> int:
    cases = select(load_cases(), args.case, args.category, not args.no_variants)
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2
    sut = build_sut(args)
    results = run_suite(cases, sut, args.runs)
    print(f"\nPierre evals: {sut.name}  ({len(cases)} scenarios x {args.runs} run(s))\n")
    for r in results:
        status = r.status(args.threshold)
        rate = f"  {r.passes}/{len(r.runs)}" if args.runs > 1 else ""
        print(f"  {ICON[status]} [{r.case.id:<7}] {r.case.title}{rate}")
        if status == "pass":
            continue
        shown = set()
        for run in r.runs:
            for c in run.checks:
                line = (c.status, c.where, c.name, c.detail)
                if c.status != "pass" and line not in shown and (status == "fail") == (c.status == "fail"):
                    shown.add(line)
                    print(f"       {c.status}: {c.where}, {c.kind} {c.name}: {c.detail}")
    s = summarise(results, args.threshold)
    print(f"\n  {s['passed']}/{s['cases']} passed, {s['failed']} failed, {s['incomplete']} incomplete"
          f"   checks: {s['checks'].get('pass', 0)} pass, {s['checks'].get('fail', 0)} fail, "
          f"{s['checks'].get('unobservable', 0)} unobservable")
    if args.runs > 1:
        print(f"  {args.runs} clean runs cannot rule out a failure rarer than "
              f"{blind_spot(args.runs):.0%} of requests.")
    print()
    if args.json:
        Path(args.json).write_text(json.dumps(to_json(results, sut.name, args.threshold), indent=2))
    if args.markdown:
        Path(args.markdown).write_text(to_markdown(results, sut.name, args.threshold))
    failing = sorted(r.case.id for r in results if r.status(args.threshold) == "fail")
    if args.write_baseline:
        Path(args.write_baseline).write_text(json.dumps(
            {"sut": sut.name, "known_failures": failing}, indent=2) + "\n")
        print(f"  baseline written: {len(failing)} known failure(s)\n")
        return 0
    if args.baseline:
        known = set(json.loads(Path(args.baseline).read_text())["known_failures"])
        selected = {r.case.id for r in results}
        new, fixed = sorted(set(failing) - known), sorted((known & selected) - set(failing))
        print(f"  against baseline: {len(new)} new failure(s), {len(fixed)} fixed, "
              f"{len(set(failing) & known)} still known")
        if new:
            print(f"  NEW: {', '.join(new)}")
        if fixed:
            print(f"  fixed, remove from the baseline: {', '.join(fixed)}")
        print()
        return 1 if new or (args.strict and s["incomplete"]) else 0
    if s["failed"] or (args.strict and s["incomplete"]):
        return 1
    return 0


def _matrix(cases):
    return detection_matrix(cases, lambda fault: ReferencePipeline([fault]))


def cmd_matrix(args) -> int:
    matrix = _matrix(load_cases())
    width = max(map(len, FAULTS))
    print(f"\nDetection matrix: each known failure re-injected into the reference pipeline\n")
    for fault, killers in matrix.killed_by.items():
        mark = ICON["pass"] if killers else ICON["fail"]
        print(f"  {mark} {fault:<{width}}  {FAULTS[fault].origin:<8}  "
              f"{', '.join(killers) or 'NOT CAUGHT'}")
    print(f"\n  detection score: {matrix.score:.0%} "
          f"({len(matrix.killed_by) - len(matrix.survivors)}/{len(matrix.killed_by)} faults caught)")
    for fault, missing in matrix.missed_expectations.items():
        print(f"  {fault}: expected to be caught by {', '.join(missing)}, was not")
    if matrix.idle_cases:
        print(f"  cases that catch no known fault: {', '.join(matrix.idle_cases)}")
    print()
    return 1 if matrix.survivors or matrix.missed_expectations else 0


def cmd_report(args) -> int:
    cases = load_cases()
    sut = ReferencePipeline()
    results = run_suite(cases, sut)
    matrix = _matrix(cases)
    for path in write_all(ROOT, results, sut.name, 1.0, matrix, cases):
        print(f"wrote {path.relative_to(ROOT)}")
    s = summarise(results, 1.0)
    return 1 if s["failed"] or matrix.survivors or matrix.missed_expectations else 0


def cmd_list(args) -> int:
    for c in load_cases():
        if not c.variant_of:
            print(f"{c.id:<6} {c.category:<24} {c.origin:<10} {c.title}")
    print()
    for f in FAULTS.values():
        print(f"{f.name:<30} {f.origin:<9} {f.summary}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="pierre_evals", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the cases against a system under test")
    run.add_argument("--sut", choices=["reference", "http", "arcflow"], default="reference")
    run.add_argument("--url", default="http://localhost:3000", help="base URL for --sut http")
    run.add_argument("--arcflow", default="../ArcFlow", metavar="PATH",
                     help="ArcFlow checkout for --sut arcflow")
    run.add_argument("--baseline", metavar="PATH",
                     help="JSON file of known failures: only failures outside it fail the run")
    run.add_argument("--write-baseline", metavar="PATH",
                     help="record the current failures as the baseline")
    run.add_argument("--fault", action="append", metavar="NAME[@RATE]",
                     help="re-inject a known fault into the reference pipeline (repeatable)")
    run.add_argument("--runs", type=int, default=1, help="runs per scenario")
    run.add_argument("--threshold", type=float, default=1.0,
                     help="share of runs that must not fail (default 1.0)")
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--case", nargs="*", help="only these case ids")
    run.add_argument("--category", choices=CATEGORIES)
    run.add_argument("--no-variants", action="store_true", help="skip phrasing variants")
    run.add_argument("--strict", action="store_true", help="also fail on incomplete scenarios")
    run.add_argument("--json", metavar="PATH")
    run.add_argument("--markdown", metavar="PATH")
    run.set_defaults(fn=cmd_run)

    sub.add_parser("matrix", help="re-inject every known fault").set_defaults(fn=cmd_matrix)
    sub.add_parser("report", help="regenerate results/ and docs/cases.md").set_defaults(fn=cmd_report)
    sub.add_parser("list", help="list cases and faults").set_defaults(fn=cmd_list)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
