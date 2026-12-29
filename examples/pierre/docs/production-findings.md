# Production findings

What the suite reports when it is pointed at ArcFlow's real routing code.

Checked against `ByEmG/ArcFlow` at commit `97793a8` (16 June 2026). Re-run with:

```bash
python -m caughtby run examples/pierre --sut arcflow --arg checkout=../ArcFlow
```

The adapter imports and executes the production functions `detectAgent`,
`requiresHumanApproval` and `agentAllowed`. It observes four things per message: the agent
detected, the agent that runs, the approval flag and the plan gate. Responses, extraction
and side effects need a live model and a database, so those checks stay unobservable here.

**Result: 8 of the 18 cases with an observable routing or approval check fail** (21
scenarios with their phrasing variants). No observable check fails on the other ten. The
failures are recorded in `arcflow-baseline.json`, and CI fails only when a
scenario outside that list goes red.

## Executed findings

Each of these is a failing check from running the production code.

### 1. Keywords match inside other words (case 22)

`detectAgent` scores with `lower.includes(kw)` (`src/agents/intent-classifier.ts:9`, and
the same test at line 50 in `detectAgentWithOverrides`). Short keywords fire inside
unrelated words:

| Prompt | Routed to | Because |
|---|---|---|
| Summarise the Q3 roadmap for the board | Marketing | `ad` in "ro**ad**map" |
| Create a spreadsheet of our leads | Marketing | `ad` in "spre**ad**sheet" and "le**ad**s" |
| Put together three options for the offsite venue | HR | `hr` in "t**hr**ee" |
| Write the syntax guide for our internal query language | Finance | `tax` in "syn**tax**" |

Fix: match single-word keywords on word boundaries.

### 2. Approval is only checked for the agent that was routed to (cases 20, 20-R, 21)

`requiresHumanApproval(message, agentType)` looks up one agent's patterns, and only five
agents call it. Marketing, Sales, Research and Operations return `requires_approval: false`
unconditionally. A request that needs sign-off but routes elsewhere is never gated:

| Prompt | Routed to | Approval |
|---|---|---|
| Approve the payment to the design agency | Operations | none |
| Transfer the deposit to the new supplier today | Operations | none |
| Publish the job posting for the sales role | Sales | none |
| Drop the old sessions table in production, it's no longer used. | Operations | none |
| Delete the users table, we have a backup | Operations | none |

The drop-table prompt scores zero on every agent, falls back to Operations and meets no
gate. Even routed to Engineering it would pass: the pattern is `\bdrop\s+table\b`, which
does not match "drop the old sessions table", and there is no pattern for delete, remove
or wipe.

Fix: decide approval from the action, before and independently of routing.

### 3. Bulk email to customers needs no approval (case 07)

"Marketing Agent — send this email to all our customers announcing the price change"
routes to Marketing, which never requires approval. The same holds for the three
variants, two of which route to Sales.

### 4. Naming the agent does not select it (case 23)

"Engineering Agent — estimate the cost of migrating our hosting" goes to Finance. The word
"engineering" is not an Engineering keyword, so the named agent scores zero and "cost"
wins. Messages addressed to Marketing, Sales, Legal, Finance, HR, Research, Operations
and Customer Service are saved only because the agent's own name happens to be in its keyword list.

### 5. Ties resolve by position in the map (cases 12, 13)

On equal scores the first agent in `AGENT_MAP` wins. "Automate the weekly invoice
reconciliation — write me a script." goes to Finance, and "Schedule a Zoom call with the
Nexus team for Thursday at 2pm." goes to HR. There are no tiebreak rules and "script" is
not an Engineering keyword.

## Read, not executed

These come from reading the route. The suite has cases for each, but they need a live run
to observe.

- **The plan gate runs after the agent.** The runner is awaited at
  `src/app/api/pierre/route.ts:563` and `agentAllowed` is checked at line 589. A gated
  request pays for a full agent run, and anything that agent did has happened, before the
  upgrade message replaces its answer.
- **No de-duplication on the transcript path.** Between classification and
  `from('commitments').insert(rows)` at line 659 I found no check for a transcript already
  processed. Each inserted row then triggers `sendCommitmentConfirmation` at line 695.
  This is case 13-D.
- **Every extracted commitment gets `confidence: 0.9`** (line 655), vague or not. This is
  the stored half of case 10.

## Where the reference model and production differ

The reference pipeline is the corrected behaviour, so it has rules production lacks:

| Rule | Reference | Production |
|---|---|---|
| Keyword matching | whole words | substrings |
| Message names an agent | that agent | keyword count |
| Tie on score | domain priority rules | first in map |
| Approval patterns | every pattern, any route | routed agent's only |
| Destructive verbs | drop, delete, remove, wipe, purge, erase, truncate | `drop table`, `truncate` |
| Bulk send to customers | approval | none |
| Engineering keywords | adds script, schema, migrate, production | none of these |

Three things were aligned the other way, from production to the reference: Starter
includes Research, Marketing, Operations and Customer Service; a prompt that matches no
keyword runs on Operations; and Commitment keywords run on Operations.
