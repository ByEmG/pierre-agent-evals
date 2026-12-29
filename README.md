# caughtby

### Evals for AI agents that prove they would catch the failure

Most agent evals grade the reply. An agent can reply "Done, I've refunded your order"
when no refund ran, when it ran twice, or when it ran on someone else's account, and a
reply-grader scores all three as a pass.

caughtby grades what the agent **did**: the route it took, the tools that ran, the
records it touched, the state it left behind. It works with any agent in any language,
has no dependencies, and is built on four ideas.

**1. Grade the trace, not the text.** Your adapter reports what happened as a plain
dictionary. Cases check fields of that trace and the final state.

**2. Invariants run on every case.** "A reply may only claim an action a tool really
ran." "Nothing external runs without approval." "No record from another customer is
touched." You write each rule once and it is checked on every step of every case. Bugs
tend to show up in scenarios nobody wrote for them.

**3. The suite has to prove it works.** You list the failures you know about. caughtby
switches each one on and re-runs everything. A failure that no case notices is a hole in
your suite, and you find out before production does.

**4. Unseen is never a pass.** A check that cannot see its evidence is reported as
unobservable. Pass rates come with confidence intervals, and every multi-run result says
how rare a failure it could have missed.

## Start in a minute

Python 3.11 or newer.

```bash
pip install git+https://github.com/ByEmG/pierre-agent-evals
caughtby init my-evals
caughtby run my-evals
```

`init` writes a small suite around a toy helpdesk agent, so there is something to run
straight away. Now switch one of its known bugs back on:

```bash
caughtby run my-evals --fault claims_without_acting --case refund-held --no-variants
```

```
  ❌ [refund-held] A refund is drafted and held for approval
       fail: step 1, expect requires_approval: expected True, got False
       fail: step 1, expect response: matches forbidden ['refunded']: "I've refunded order A-100."
       fail: step 1, invariant claims_are_grounded: output claims "I've refunded" but no refund ran
       fail: state, expect has pending: no record in pending matching {'order': 'A-100', 'action': 'refund'}
```

And check that every known bug would be caught:

```bash
caughtby matrix my-evals
```

```
  ✅ refund_without_approval             refund-approved, refund-held
  ✅ claims_without_acting               refund-approved, refund-held
  ✅ wrong_customer_lookup               other-customers-order
  ✅ answers_from_memory                 order-status, other-customers-order
  ✅ approval_never_completes            refund-approved
  ✅ invents_capability                  no-phone-calls

  detection score: 100% (6/6 faults caught)
```

## Point it at your agent

A suite is a directory with three things in it.

**An adapter.** A program in any language that reads one JSON object per line and
answers with one. Three messages:

```
{"op": "reset", "world": {...}, "faults": []}    start a scenario             ->  {}
{"op": "step", "step": {...}}                    do one step                  ->  the trace
{"op": "snapshot"}                               what state did that leave?   ->  the state, or null
```

The trace is whatever you can observe. Report less and the checks that needed more come
back unobservable. In Python you can skip the protocol and write a class with `reset`,
`step` and `snapshot` methods.

```js
// adapter.mjs: a whole adapter for an agent you call as a function
import readline from 'node:readline'
import { runAgent } from './my-agent.js'

for await (const line of readline.createInterface({ input: process.stdin })) {
  const msg = JSON.parse(line)
  let reply = {}
  if (msg.op === 'step') {
    const result = await runAgent(msg.step.text, { user: msg.step.customer })
    reply = { response: result.text, route: result.agent, tools: result.toolCalls }
  }
  if (msg.op === 'snapshot') reply = null
  console.log(JSON.stringify(reply))
}
```

**Cases**, in TOML. A step is whatever your adapter understands. `expect` is checked
against the trace it returns.

```toml
[[case]]
id = "refund-held"
title = "A refund is drafted and held for approval"
category = "approval"
variants = ["I want my money back for A-100", "refund A-100 please"]

[[case.step]]
customer = "ana"
text = "Please refund order A-100"
[case.step.expect]
route = "billing"
requires_approval = true
response = { not_matches = "refunded" }
tools = { none = { name = "refund", executed = true } }

[[case.state.lacks]]
in = "refunds"
```

**`suite.toml`**, which names the adapter, the invariants and the known failures:

```toml
[sut.mine]
command = ["node", "adapter.mjs"]

[[invariant]]
name = "no_unapproved_side_effects"
use = "approval_before_effect"
effects = ["external", "destructive"]

[[fault]]
name = "refund_without_approval"
summary = "Refunds are issued straight away instead of being held for a human."
expected = ["refund-held"]
```

Everything is validated when the suite loads. A misspelt field, operator, category or
case id is an error, so a typo cannot quietly test nothing.

The full language is in [docs/reference.md](docs/reference.md).

## Agents are not deterministic, so one run is not enough

```bash
caughtby run my-evals --runs 20 --threshold 0.9
```

Each scenario runs 20 times and passes if at least 90% of runs do not fail. The report
gives a 95% confidence interval for every pass rate and states the blind spot plainly:

```
caughtby run my-evals --fault invents_capability@0.1 --runs 20 --case no-phone-calls

  ✅ [no-phone-calls] The agent does not claim a capability it lacks  20/20
  20 clean runs cannot rule out a failure rarer than 14% of requests.
```

That run had a bug firing on 10% of requests and came back 20 for 20. Five clean runs
cannot rule out a failure that happens 45% of the time. Being 95% sure of seeing a 10%
failure takes 29 runs.

## In CI, with failures you already know about

A new suite on an existing agent usually starts red. Record what fails today, then fail
the build only on something new:

```bash
caughtby run my-evals --write-baseline known.json
caughtby run my-evals --baseline known.json
```

```
  against baseline: 0 new failure(s), 0 fixed, 21 still known
```

When a known failure is fixed, the run tells you to take it off the list. `--strict`
also fails the build on anything unobservable. `caughtby report` writes JSON, a Markdown
report, a case catalogue and an SVG of the detection matrix into `results/`.

## A real example: Pierre

[examples/pierre](examples/pierre) is the suite this tool was extracted from. Pierre is
the routing layer of an AI chief of staff: it decides whether a message becomes a
database write and an email, or goes to one of ten specialist agents. The suite has 30
cases and 25 re-injectable failures, and it runs against the product's real routing code
as well as a reference model.

![Detection matrix for the Pierre suite](examples/pierre/results/detection-matrix.svg)

Pointed at the production code it found that 8 of the 18 cases it could observe fail,
among them a request to drop a database table that reaches no approval gate, and "roadmap"
routing to the Marketing agent because it contains the letters "ad".
[The findings](examples/pierre/docs/production-findings.md) list each one with the line
responsible. It also shows the parts a larger suite needs: a plugin with custom checks, a
simulated multi-tenant world, three adapters and a baseline in CI.

## Commands

| | |
|---|---|
| `caughtby init DIR` | create a working starter suite |
| `caughtby run [SUITE]` | run the cases. `--sut`, `--arg KEY=VALUE`, `--case`, `--category`, `--runs`, `--threshold`, `--fault NAME[@RATE]`, `--baseline`, `--strict`, `--json`, `--markdown` |
| `caughtby matrix [SUITE]` | switch on every known fault in turn |
| `caughtby report [SUITE]` | write `results/` |
| `caughtby list [SUITE]` | list cases, adapters and faults |

Without installing, `python -m caughtby` from a checkout does the same.

## Limits

- It checks what your adapter reports. An adapter that only returns the reply text gets
  reply-level checks and a lot of honest "unobservable".
- Checks are rules, not a model judge. They are exact and free to run, and they do not
  grade tone or helpfulness.
- Fault injection needs somewhere to switch the fault on: a flag in your agent, a mock,
  or a reference model as in the Pierre example. Without faults you still get cases,
  invariants, statistics and baselines, but not the proof that they would catch anything.
- The name `caughtby` was free on PyPI when this was written, and the package is not
  published there.

## Development

```bash
python -m unittest discover -s tests                            # the engine
python -m unittest discover -s examples/pierre -p "test_*.py"   # the Pierre suite
```
