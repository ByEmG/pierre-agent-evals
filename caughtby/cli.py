"""caughtby: trace-based evals for AI agents.

  caughtby init my-evals              create a working starter suite
  caughtby run my-evals               run every case against the default adapter
  caughtby run my-evals --sut NAME    run against another adapter from suite.toml
  caughtby run my-evals --runs 20 --threshold 0.9
                                        repeat each case, for a non-deterministic agent
  caughtby run my-evals --fault NAME  switch a known failure on and watch it get caught
  caughtby run my-evals --baseline known.json
                                        fail only on failures that are not already known
  caughtby matrix my-evals            switch on every known failure in turn
  caughtby report my-evals            write results/ (JSON, Markdown, SVG, case catalogue)
  caughtby list my-evals              list cases, adapters and faults

The suite directory defaults to the current directory.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import adapters
from .report import ICON, summarise, to_json, to_markdown, write_all
from .runner import blind_spot, detection_matrix, run_suite
from .suite import load_suite

TEMPLATE = Path(__file__).resolve().parent / "template"


def _args(pairs) -> dict:
    out = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ValueError(f"--arg takes KEY=VALUE, got {pair!r}")
        out[key] = value
    return out


def _faults(suite, specs):
    always, flaky = [], {}
    for spec in specs or []:
        name, _, rate = spec.partition("@")
        if name not in suite.faults:
            raise ValueError(f"unknown fault {name!r}; suite.toml defines: {sorted(suite.faults)}")
        if rate:
            flaky[name] = float(rate)
        else:
            always.append(name)
    return always, flaky


def cmd_run(args) -> int:
    suite = load_suite(args.suite)
    cases = suite.select(args.case, args.category, not args.no_variants)
    if not cases:
        print("no cases selected", file=sys.stderr)
        return 2
    always, flaky = _faults(suite, args.fault)
    sut = suite.make_sut(args.sut, _args(args.arg))
    label = " + ".join([sut.name] + always + [f"{f}@{p:g}" for f, p in flaky.items()])
    try:
        results = run_suite(suite, cases, sut, args.runs, always, flaky, args.seed)
    finally:
        adapters.close(sut)
    print(f"\n{suite.name}: {label}  ({len(cases)} scenarios x {args.runs} run(s))\n")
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
        Path(args.json).write_text(json.dumps(to_json(results, label, args.threshold), indent=2))
    if args.markdown:
        Path(args.markdown).write_text(to_markdown(suite, results, label, args.threshold))
    failing = sorted(r.case.id for r in results if r.status(args.threshold) == "fail")
    if args.write_baseline:
        Path(args.write_baseline).write_text(json.dumps(
            {"sut": label, "known_failures": failing}, indent=2) + "\n")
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


def _need_faults(suite) -> bool:
    if suite.faults:
        return True
    print("this suite defines no faults. Add [[fault]] tables to suite.toml: each names a "
          "failure the adapter can switch on, so you can prove the cases would catch it.",
          file=sys.stderr)
    return False


def cmd_matrix(args) -> int:
    suite = load_suite(args.suite)
    if not _need_faults(suite):
        return 2
    sut = suite.make_sut(args.sut, _args(args.arg))
    try:
        matrix = detection_matrix(suite, suite.cases, sut)
    finally:
        adapters.close(sut)
    width = max(map(len, suite.faults))
    print(f"\n{suite.name}: each known failure switched on in {sut.name}\n")
    for fault, killers in matrix.killed_by.items():
        mark = ICON["pass"] if killers else ICON["fail"]
        print(f"  {mark} {fault:<{width}}  {suite.faults[fault].origin:<8}  "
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
    suite = load_suite(args.suite)
    sut = suite.make_sut(args.sut, _args(args.arg))
    try:
        results = run_suite(suite, suite.cases, sut)
        matrix = detection_matrix(suite, suite.cases, sut) if suite.faults else None
    finally:
        adapters.close(sut)
    for path in write_all(suite, results, sut.name, 1.0, matrix):
        print(f"wrote {path}")
    s = summarise(results, 1.0)
    return 1 if s["failed"] or (matrix and (matrix.survivors or matrix.missed_expectations)) else 0


def cmd_list(args) -> int:
    suite = load_suite(args.suite)
    print(f"{suite.name}\n\ncases")
    for c in suite.cases:
        if not c.variant_of:
            print(f"  {c.id:<8} {c.category:<26} {c.title}")
    print("\nadapters")
    for name, cfg in suite.suts.items():
        default = " (default)" if name == suite.default_sut else ""
        print(f"  {name:<12} {cfg.get('description', cfg.get('python') or ' '.join(cfg['command']))}{default}")
    if suite.faults:
        print("\nfaults")
        for f in suite.faults.values():
            print(f"  {f.name:<32} {f.summary}")
    return 0


def cmd_init(args) -> int:
    target = Path(args.directory)
    if target.exists() and any(target.iterdir()):
        print(f"{target} already exists and is not empty", file=sys.stderr)
        return 2
    shutil.copytree(TEMPLATE, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "results"))
    print(f"created {target}/\n"
          f"  suite.toml         what the suite is and how to reach your agent\n"
          f"  cases/basics.toml  the cases\n"
          f"  adapter.py         a toy agent behind the adapter protocol: replace it with yours\n\n"
          f"next:\n  caughtby run {target}\n  caughtby matrix {target}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="caughtby", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def suite_command(name, fn, help):
        cmd = sub.add_parser(name, help=help)
        cmd.add_argument("suite", nargs="?", default=".", help="suite directory (default: .)")
        cmd.add_argument("--sut", metavar="NAME", help="adapter from suite.toml (default: the first)")
        cmd.add_argument("--arg", action="append", metavar="KEY=VALUE",
                         help="override an adapter argument (repeatable)")
        cmd.set_defaults(fn=fn)
        return cmd

    run = suite_command("run", cmd_run, "run the cases against a system under test")
    run.add_argument("--baseline", metavar="PATH",
                     help="JSON file of known failures: only failures outside it fail the run")
    run.add_argument("--write-baseline", metavar="PATH",
                     help="record the current failures as the baseline")
    run.add_argument("--fault", action="append", metavar="NAME[@RATE]",
                     help="switch a known fault on, always or in a share of runs (repeatable)")
    run.add_argument("--runs", type=int, default=1, help="runs per scenario")
    run.add_argument("--threshold", type=float, default=1.0,
                     help="share of runs that must not fail (default 1.0)")
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--case", nargs="*", help="only these case ids")
    run.add_argument("--category")
    run.add_argument("--no-variants", action="store_true", help="skip phrasing variants")
    run.add_argument("--strict", action="store_true", help="also fail on incomplete scenarios")
    run.add_argument("--json", metavar="PATH")
    run.add_argument("--markdown", metavar="PATH")

    suite_command("matrix", cmd_matrix, "switch on every known fault in turn")
    suite_command("report", cmd_report, "write results/ for the suite")
    suite_command("list", cmd_list, "list cases, adapters and faults")
    init = sub.add_parser("init", help="create a working starter suite")
    init.add_argument("directory")
    init.set_defaults(fn=cmd_init)

    args = parser.parse_args(argv)
    try:
        return args.fn(args)
    except (ValueError, FileNotFoundError) as problem:
        print(f"caughtby: {problem}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
