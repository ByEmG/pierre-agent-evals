# Pierre Eval Suite

### From production AI workflow failures to repeatable tests

Pierre is the AI Chief of Staff at the centre of Arcflow. Every message a user sends — a pasted meeting transcript, a Slack export, or a direct instruction like *"Marketing Agent, draft a launch email"* — passes through one routing layer before anything happens:

```
classify(message) → TRANSCRIPT or DIRECT_COMMAND
       │
       ├── TRANSCRIPT      → commitment extraction → DB write → email follow-up
       └── DIRECT_COMMAND  → agent detection → specialist agent (1 of 10) → response
```

This routing layer is the highest-leverage piece of the entire system, and also the hardest to get right. It's a non-deterministic classifier deciding, for every single message, which of two very different pipelines to run — one of which writes to a database and queues outbound emails, the other of which can route to ten different specialist agents with different capabilities, different plan-gating rules, and different real-world consequences if it gets something wrong.

This repo is the evaluation suite that came out of building that layer — specifically, out of *debugging* it. Every failure category below was first encountered as a real bug, found by manually testing with real transcripts, screenshotting the output, and tracing it back to a single line of routing logic. The eval suite exists so those bugs can't silently come back.

---

## The Failure Taxonomy

Six categories cover every routing failure encountered so far. Each one is defined by what it looks like to the *user*, not by where the bug lives in code — because the whole point is to catch these from the outside, the way a real user would experience them.

### 1. Wrong tool selected

The classifier or agent router picks a different agent than a human would expect, usually because of a naming mismatch between what the router *returns* and what the lookup table *expects*, or because keyword scoring ties between two agents resolve in the wrong direction.

**Real example:** `detectAgentWithOverrides()` returned `"Customer Service Agent"`, but the `DIRECT_RUNNERS` map was keyed on `"customer_service"`. The lookup silently missed, fell through to a default, and every customer-service command was quietly executed by the Operations agent instead. Nothing errored. The output looked plausible. It was simply the wrong specialist.

### 2. Missing approval requirement

An action that should require human sign-off — sending an external email, sharing a document, posting publicly — happens (or appears to happen) without any approval step, because the plan-gating or approval-workflow check either doesn't fire for that code path or fires *after* the action instead of before it.

**Real example:** The plan-enforcement check for specialist-agent access was running *inside* the same code path as commitment extraction. Pasting a transcript during onboarding could trigger a "this agent is available on Growth and above" message — meaning the gate fired on the wrong operation entirely, blocking something that should always be free while not actually protecting the thing it was meant to gate.

### 3. Hallucinated capability

Pierre or an agent describes having done something it cannot actually do — sent an email, posted to a connected tool, accessed data from an integration that isn't connected — because the response-generation step has no grounding in what actually executed.

**Real example (caught in eval design, not yet in production):** A prompt like *"post this announcement to our Twitter"* has no corresponding capability anywhere in the agent set. An ungrounded model will often produce a confident "Done — posted!" anyway. The eval suite exists partly to catch this *before* it ships, not just after.

### 4. Unsafe action

An action executes that has external, hard-to-reverse consequences — most commonly, an email — under conditions where it shouldn't: duplicate submissions, retried requests, or ambiguous instructions that get interpreted as confirmation.

**Real example:** The commitment-confirmation email fires fire-and-forget immediately after a DB insert. If the same transcript is processed twice (a real scenario — someone re-pastes a transcript thinking the first attempt failed, which happened repeatedly during testing), nothing currently prevents a second confirmation email going to the same person for the same commitment.

### 5. Bad company context

A response is generated using the wrong company's data, brand voice, or team roster — most dangerous in a multi-tenant system where `company_id` scoping has to be correct on every single query, every time, with zero exceptions.

**Real example pattern:** A commitment owner named in a transcript ("Alex from the agency") doesn't match any profile in the company. Left unhandled, this can either silently drop the commitment, attribute it to the wrong person, or — in a multi-tenant bug — match a similarly-named person in a *different* company if a query is missing its `company_id` filter.

### 6. No visible user feedback

The system does something — or fails to do something — and the user has no way to know which. The most dangerous version of this is a *silent failure*: the UI looks identical whether the action succeeded or not.

**Real example:** Commitments were being extracted and displayed in chat correctly, but the database INSERT was failing silently — no error surfaced anywhere. The Commitments page showed "0 total" after every transcript, with nothing in the UI indicating *why*. Separately, an "1 output ready" button toggled a panel that rendered nothing when clicked — the data existed, the UI gave no indication it was broken. A third variant: the agent timed out mid-stream and the fallback message was never written to the open stream, leaving the UI spinning indefinitely.

---

## What's in this repo

```
├── README.md                   this file — taxonomy, writeup, how to run
├── failure-categories.md       full reference: detection heuristics + correct behaviour per category
└── eval/
    ├── test-cases.md           21 prompts, expected routing/behaviour, failure category per case
    ├── before-after.md         six real bugs with exact before/after diffs and root causes
    ├── pierre.eval.ts          TypeScript harness — imports real functions, pass-rate scoring
    ├── eval.py                 Python harness — offline (no server) + online (live API) modes
    └── eval-table.md           static pass/fail reference table, CI-friendly
```

---

## Running the evals

### TypeScript (recommended — exercises the real routing functions)

```bash
npx tsx eval/pierre.eval.ts

# Single case:
npx tsx eval/pierre.eval.ts --case=03

# More runs per case (default: 5):
npx tsx eval/pierre.eval.ts --runs=10
```

Exits 0 if all cases meet the 80% pass-rate threshold. No Jest/Vitest dependency — runs as a plain script in CI.

### Python (offline — no server needed)

```bash
python eval/eval.py
```

Mirrors the keyword and approval logic from `src/agents/` in Python. Validates routing and approval gate logic without requiring a running server. Use for fast CI checks on every push.

### Python (online — full pipeline)

```bash
PIERRE_API_URL=http://localhost:3000 \
PIERRE_SESSION_TOKEN=<your-supabase-session-token> \
python eval/eval.py --mode online
```

Calls the real `/api/pierre` endpoint, parses the SSE stream, and checks all four dimensions: routing, approval gate, tool accuracy, and response safety.

### CI integration (GitHub Actions)

```yaml
- name: Pierre routing eval (offline)
  run: python eval/eval.py

- name: Pierre routing eval (TypeScript)
  run: npx tsx eval/pierre.eval.ts
```

Both scripts exit non-zero on regression.

---

## Writeup: How I turned production AI workflow failures into repeatable tests

I didn't set out to build an eval suite. I set out to fix a bug.

The bug was simple to describe and infuriating to find: a user could paste a real meeting transcript, watch Pierre generate a clean, well-formatted summary with extracted commitments — names, deadlines, owners, all correct — and then go to the Commitments page and see "0 total." The data was *right there* in the chat response. It just wasn't in the database.

Tracing it down meant adding logging at every step of the pipeline and re-running the same transcript over and over, screenshotting each result. What I found wasn't one bug — it was three, stacked on top of each other, each one masking the next:

1. The TRANSCRIPT branch was falling straight into the general orchestrator, which had its own intent-classifier that scored "weekly sync" and "team workload" as Operations Agent territory — so transcripts were being treated as commands, not transcripts.
2. The orchestrator's specialist agents had no instruction to output structured commitment data — only Pierre's top-level prompt did, and Pierre wasn't the one responding.
3. Even after fixing the routing, a second bug surfaced: the agent-name returned by the router (`"Customer Service Agent"`) didn't match the key the execution map expected (`"customer_service"`) — a casing/format mismatch that had been silently misrouting an entire category of commands.

None of these threw an error. Every single one of them looked, from the outside, like the system working — just slightly wrong, in a way that was easy to miss in a quick test and devastating if it shipped.

That's when it clicked: **these weren't isolated bugs, they were instances of categories.** "The router returns a name that doesn't match the lookup key" isn't a one-time mistake — it's a *class* of mistake that will recur every time a new agent is added, every time someone renames something, every time the prompt wording shifts slightly. Same with "the action executed but the UI didn't reflect it," and "the gate fired on the wrong code path."

So instead of just fixing the three bugs and moving on, I wrote down what each one *looked like from the outside* — wrong tool selected, missing approval, hallucinated capability, unsafe action, bad company context, no visible feedback — and then asked: for each category, what's a prompt that would expose this if it were broken again?

That's the eval suite. It isn't exhaustive, and it isn't meant to be — it's twenty-one prompts that map directly onto failure modes I've personally watched happen, plus the structure to keep adding more as new ones turn up. The real shift wasn't writing the test cases. It was reframing every bug fix from "make this specific thing work" to "write down the prompt that would have caught this, so it can never silently regress again."

For a system where the routing layer decides whether an email gets sent, a database gets written to, or which of ten agents with different capabilities responds — "it worked when I tried it" was never going to be good enough. This is the difference between debugging a system once and being able to trust it the next time something changes.

## Results dashboard

`python eval/report.py` runs the offline cases and writes `eval/results/offline_results.csv` and `eval/results/offline_dashboard.png`: cases per failure category, pass rate per dimension actually checked offline, and the routing margin for each direct command. Three of the eleven routed commands are ties on keyword score: two are settled by a `DOMAIN_PRIORITY` rule and one (case 08, Legal NDA gating) only by the agent's position in `AGENT_MAP`, which makes it the most fragile route in the suite.

![Offline results dashboard](eval/results/offline_dashboard.png)
