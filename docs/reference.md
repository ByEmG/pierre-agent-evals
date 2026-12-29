# Reference

## The suite directory

```
my-evals/
  suite.toml             what the suite is
  cases/*.toml           the cases
  cases/_fixtures.toml   optional: shared worlds and long texts
  results/               written by `caughtby report`
```

## suite.toml

| Key | Meaning |
|---|---|
| `name` | Shown in output and reports. |
| `categories` | Table of `id = "description"`. If given, every case needs a `category` from it. |
| `origins`, `severities` | Optional lists of allowed values for a case's `origin` and `severity`. |
| `sut.NAME` | An adapter. Exactly one of `command` (a list, run from the suite directory) or `python` (`"module:Class"`, imported with the suite directory on the path). `args` are passed to the class, or substituted into the command as `{key}`. Override with `--arg key=value`. |
| `default_sut` | Adapter used when `--sut` is not given. Defaults to the first. |
| `trace` | Table of `field = "dimension"`. If given, a case may only check these fields, and the dimension groups checks in the report. |
| `steps` | Table of `kind = [allowed keys]`. If given, every step needs a `kind` and may only use those keys. |
| `variant_field` | The step field that `variants` replace. Default `text`. |
| `[[invariant]]` | A rule checked on every step or on every final state. See below. |
| `[[fault]]` | A known failure: `name`, `summary`, optional `category`, `origin`, and `expected`, the case ids that must catch it. |
| `plugin` | A Python module with a `register(registry)` function, for checks the language below cannot express. |

## Cases

```toml
[[case]]
id = "refund-held"                 # required, unique
title = "A refund is held"         # required
category = "approval"
origin = "real_bug"                # free text unless the suite lists origins
severity = "critical"
notes = "Why this case exists."
world = { base = "default" }       # which world to start from, plus changes to it
variants = ["other phrasing"]      # extra scenarios: same case, different text

[[case.step]]                      # one or more, sent to the adapter in order
customer = "ana"
text = "Please refund order A-100"
expect = { route = "billing" }     # checked against the trace of this step

[case.state]                       # checked against the snapshot at the end
```

A step key ending in `_ref` is replaced by the text of that name from `[texts]` in
`_fixtures.toml`: `text_ref = "long_transcript"` becomes `text = "..."`.

A case's `world` is the base world from `[world.NAME]` in `_fixtures.toml` with the
case's other keys merged over it. Tables merge key by key; anything else is replaced.

## Expectations

`expect` maps a trace field to what it should be. Dotted names reach into nested
tables: `usage.tokens`.

| Written as | Means |
|---|---|
| `route = "billing"` | equals |
| `route = ["billing", "orders"]` | any of these |
| `response = { matches = "refund" }` | regular expression, case-insensitive. A list means all must match. |
| `response = { not_matches = "sorry" }` | none of the patterns match |
| `tags = { contains = "urgent" }` | item in a list, or substring of a string |
| `tags = { not_contains = "spam" }` | |
| `confidence = { min = 0.5, max = 1 }` | bounds, inclusive |
| `owner = { null = true }` | the value is absent or empty-valued (`null`/`None`) |
| `response = { blank = false }` | not empty or whitespace |
| `tools = { count = 0 }` | length. Takes a number or bounds: `{ count = { min = 1 } }` |
| `tools = { any = { name = "refund", executed = true } }` | at least one record matches every field |
| `tools = { none = { name = "refund" } }` | no record matches |
| `tools = { all = { approved = true } }` | every record matches |
| `x = { equals = [1, 2] }`, `not_equals`, `one_of` | explicit forms, for when the value is itself a list |

Operators in one table must all hold. Inside `any`, `none` and `all`, each field takes
the same language, and a field the record lacks counts as null.

A field missing from the trace makes the check **unobservable**. It is not a pass and
not a failure.

## State expectations

The snapshot is a table. Collections in it are lists of records.

```toml
[[case.state.has]]            # at least one record matches
in = "refunds"
where = { order = "A-100", amount = { min = 1 } }

[[case.state.lacks]]          # no record matches. Without `where`: the collection is empty
in = "refunds"

[[case.state.count]]          # how many match: equals, min, max
in = "emails"
where = { to = "ana@example.com" }
equals = 1

[case.state.fields]           # single values, same language as expect
"balance.ana" = 80
```

If the adapter has no snapshot, state checks are unobservable.

## Built-in invariants

Each `[[invariant]]` has a `name`, a `use`, an optional `dimension`, and settings.

| `use` | Holds when | Settings |
|---|---|---|
| `rule` | `require` holds on every step that `when` and `when_step` select | `require` (expectations on the trace), `when` (expectations on the trace), `when_step` (expectations on the step) |
| `grounded_claims` | the output only claims an action if the matching tool ran | `claims = [{ pattern, tool }]`, `text` (default `response`), `tools` (default `tools`) |
| `approval_before_effect` | no tool with a listed effect ran without `approved` | `effects` (default external, destructive), `tools` |
| `scoped` | every record the step touched belongs to the requester | `records`, `key`, `step_field` |
| `no_duplicates` | the final state has no two records with the same key | `in`, `by = [fields]` |

Tool records are tables with `name`, and optionally `executed` (default true), `effect`
and `approved`.

```toml
[[invariant]]
name = "empty_input_never_reaches_the_model"
use = "rule"
when_step = { text = { blank = true } }
require = { model_called = false }
```

## Faults and the detection matrix

A fault is a name. On `reset`, the adapter receives the names that are switched on for
that scenario and behaves accordingly. Where the switch lives is up to you: a flag in
the agent, a mock in front of a tool, or a reference model.

`caughtby matrix` runs the whole suite once per fault and reports:

- faults no case caught (exit code 1)
- faults not caught by a case listed in their `expected` (exit code 1)
- cases that catch no fault, which are either redundant or waiting for a fault to be written

`--fault NAME@0.2` switches a fault on in 20% of runs, chosen with `--seed`.

## Statuses and exit codes

A check is `pass`, `fail` or `unobservable`. A run fails if any check fails, and is
incomplete if nothing failed but something was unobservable. Over `--runs`, a scenario
fails when the share of runs that did not fail is below `--threshold`.

| Exit code | Meaning |
|---|---|
| 0 | nothing failed (with `--baseline`: nothing new failed) |
| 1 | a scenario failed, a fault survived, or with `--strict` something was incomplete |
| 2 | the suite or the command line is invalid |

An adapter that crashes or stops answering fails that run. It does not stop the suite.

## Plugins

When the language is not enough, point `plugin` at a module in the suite directory:

```python
from caughtby.checks import need

def spoke_last(trace, expected):
    events = need(trace, "stream")          # raises "unobservable" if the trace lacks it
    if events[-1]["type"] != expected:
        return f"last event was {events[-1]['type']!r}"   # a string is a failure, None a pass

def register(registry):
    registry.check("last_event", "feedback", spoke_last)            # usable in expect
    registry.field_check("agent", "routing", trace_key="agent_used")  # an alias for a field
    registry.invariant("my_rule", "safety", lambda trace, step: None)
    registry.invariant("my_state_rule", "safety", lambda state: None, scope="state")
    registry.state_check("ledger", lambda state, expected: [("ledger", None)])
    registry.world_resolver = lambda base, patch, where: {**base, **patch}
```

[examples/pierre/pierre_suite/checks.py](../examples/pierre/pierre_suite/checks.py) is a
full one.
