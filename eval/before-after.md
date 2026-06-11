# Before / After: Six Real Fixes

Each of these was found by manually pasting a real transcript or command into the live product, screenshotting the result, and tracing it back to the routing or rendering layer. They're presented in the order they were discovered — each fix exposed the next one.

---

## 1. Onboarding never reached commitment extraction

**Symptom:** A new user's very first interaction was supposed to be: paste a transcript → see Pierre extract commitments → *then* answer setup questions. Instead, every new user saw Pierre's old onboarding opener regardless of what they pasted.

**Before**

```
User pastes a full meeting transcript.

Pierre responds:
"Good to meet you. I'm Pierre — your AI Chief
of Staff. Before I can build your agent team,
I need to learn about your business. Let's
start: what's your company name?"
```

The transcript content was visible in the chat (as the user's message) but completely ignored by Pierre's response — no extraction, no acknowledgement of what was pasted.

**Root cause:** The pre-chat transcript screen was correctly built and submitting the pasted text as the first message — but the *system prompt* the route was using for onboarding was still the old five-question wizard prompt, with no instruction to look for or extract commitments first.

**After**

```
User pastes the same transcript.

Pierre responds:
"Pierre found 3 commitments:
✓ Aisha → technical spec to Tom → Friday
✓ Ben → workaround email → tomorrow
✓ Tom → NPS survey → end of day Friday

Now let me learn a bit about your company.
What's the company name?"
```

**Fix:** Updated the onboarding system prompt to a six-step sequence where step one is explicitly "extract commitments from whatever the user pastes, present them, then transition to company name" — with explicit rules (extract every commitment, estimate implied deadlines and flag them, never invent commitments for vague statements).

**Eval case:** Case 01

---

## 2. Transcripts were classified correctly but still routed as commands

**Symptom:** After adding a Sonnet-based classifier to distinguish `TRANSCRIPT` from `DIRECT_COMMAND`, transcripts *were* being correctly identified — but the response was still "Routing to Operations Agent →" followed by a generic operations-style summary, with zero rows written to the `commitments` table.

**Before**

```
classifyMessage(transcript) → "TRANSCRIPT"  ✅ correct

route.ts:
  if (messageType === 'TRANSCRIPT') {
    // falls straight into the general orchestrator
    return pierreOrchestrate(message, company, session)
  }

pierreOrchestrate() runs its OWN intent
classifier internally, which scores keywords
like "weekly sync" and "team workload" against
agent descriptions — and "Operations Agent"
wins every time for meeting-shaped text.

Operations Agent's system prompt has no
instruction to output structured commitment
data. It just summarises.

Result: Commitments page shows "0 total"
after every transcript, with no error anywhere.
```

**Root cause:** Two separate classifiers existed in the same pipeline, layered on top of each other. The new top-level classifier correctly said "this is a transcript" — but the *old* orchestrator-level classifier, which had no concept of "TRANSCRIPT" as a category, then re-classified the same text as a command and routed it to whichever specialist agent scored highest on keywords. The new classifier's correct answer was simply discarded.

**After**

```
route.ts:
  if (messageType === 'TRANSCRIPT') {
    // Run extraction directly — does not depend
    // on the orchestrator's internal routing
    await extractAndSaveCommitments(message, company, session)
    // Then let the orchestrator generate the
    // human-readable summary, in parallel
    return pierreOrchestrate(message, company, session)
  }
```

A dedicated extraction call runs *before and independently of* the orchestrator. It has one job: pull `{owner, description, deadline}` objects out of the text and write them to `commitments`. The orchestrator still runs afterward to produce Pierre's narrative summary — but the database write no longer depends on which specialist agent the orchestrator happens to pick.

**Eval cases:** Case 01, Case 06

---

## 3. The paywall fired in the middle of extraction

**Symptom:** During the *same* test that uncovered #2, before the routing fix was in place, a transcript paste sometimes produced this instead of a summary:

**Before**

```
User pastes transcript containing the words
"team workload" and references to multiple
specialist domains (research, marketing, legal).

Pierre responds:
"The Research Agent, Marketing Agent, Legal
Agent is available on the Growth plan and
above. Upgrade to unlock all eight specialist
agents."
```

This is a genuinely confusing message: Pierre — the entity speaking — is telling the user that *Pierre* requires an upgrade. And it happened *instead of* showing any extracted commitments, on a brand-new trial account that should have unrestricted access to commitment extraction.

**Root cause:** Because of bug #2, the transcript was being routed through the orchestrator's general agent-selection path — the same path that, for a `DIRECT_COMMAND`, checks plan limits before invoking a specialist agent. A transcript full of varied content (mentions of research, marketing, legal topics) caused the orchestrator to attempt to invoke *multiple* gated agents simultaneously, and the plan-enforcement check fired before any of them — including before the (separate, ungated) extraction step had a chance to run.

**After**

Once bug #2 was fixed — extraction runs as its own step, independent of the orchestrator's agent selection — this stopped occurring as a side effect. But the underlying gap was made explicit as its own rule:

```
Plan enforcement check, restated:

  if (isOnboarding || messageType === 'TRANSCRIPT') {
    // Commitment extraction is free on every plan,
    // including trial. Never gate this path.
    skip plan-enforcement entirely
  }

  // Plan enforcement only applies to
  // DIRECT_COMMAND → specialist agent invocations
```

**Eval case:** Case 06

---

## 4. Agent name format mismatch silently misrouted commands

**Symptom:** Sending *"Customer service agent — draft a response to a billing complaint"* produced a response, but it was generic operational language — not the customer-service-specific tone or content expected. No error. The response was plausible enough that this could easily have shipped unnoticed.

**Before**

```
detectAgentWithOverrides(message, companyId)
  → returns "Customer Service Agent"

DIRECT_RUNNERS = {
  'operations': operationsAgent,
  'research': researchAgent,
  'marketing': marketingAgent,
  'customer_service': customerServiceAgent,
  'legal': legalAgent,
  'finance': financeAgent,
  'people': peopleAgent,
}

DIRECT_RUNNERS["Customer Service Agent"]
  → undefined
  → falls back to DIRECT_RUNNERS['operations']
```

The string returned by the detector (`"Customer Service Agent"` — title case, with the word "Agent", space-separated) never matched any key in the execution map (`customer_service` — lowercase, underscore-separated, no "Agent" suffix). JavaScript's `undefined` fallback silently selected Operations every time, for *every* agent whose detector output didn't happen to already match its map key by coincidence.

**After**

```
const AGENT_TO_DEPARTMENT: Record<string, string> = {
  "Customer Service Agent": "customer_service",
  "Marketing Agent": "marketing",
  "Sales Agent": "sales",
  "Legal Agent": "legal",
  "Finance Agent": "finance",
  "Research Agent": "research",
  "Operations Agent": "operations",
  "HR Agent": "hr",
  "Engineering Agent": "engineering",
  "Commitment Agent": "commitments",
}

function resolveAgentKey(detected: string): string {
  if (AGENT_TO_DEPARTMENT[detected]) {
    return AGENT_TO_DEPARTMENT[detected]
  }
  // Fallback: normalize rather than silently defaulting
  return detected
    .toLowerCase()
    .replace(/\s+agent$/i, "")
    .replace(/\s+/g, "_")
}

DIRECT_RUNNERS[resolveAgentKey(detected)]
```

The fallback path now *normalizes* an unrecognized name (lowercase, strip "agent" suffix, replace spaces with underscores) rather than defaulting to Operations — so a future agent added to the detector but not yet added to `AGENT_TO_DEPARTMENT` fails in a way that's at least *traceable* to the right intended agent, rather than silently becoming Operations.

**Eval cases:** Case 03 (exact scenario), Case 04 (different format, to catch incomplete normalization)

---

## 5. An output existed but the UI made it invisible

**Symptom:** After a direct command produced a result, a small "1 output ready" indicator appeared at the bottom of the chat. Clicking it toggled a panel — which displayed nothing. The data existed (it was visible elsewhere, in the chat response itself); the panel simply had no rendering logic for it.

**Before**

```
[Chat response from Marketing Agent — visible, correct]

────────────────────────────
  1 output ready  ▾
────────────────────────────
  (panel expands, shows nothing)
```

From the user's perspective: a UI element appeared, implying there was *additional* content beyond the chat response. Clicking it produced an empty box. Was this a bug? Was there supposed to be more? There was no way to tell.

**Root cause:** The output panel was built to render structured agent-output objects (e.g., a commitment-extraction JSON payload) generically. For direct commands, the agent's response was plain conversational text — already fully shown in the chat — but the panel still rendered its (empty) "structured output" slot, because the chat response and the "output" were, for this code path, the same content represented twice, once correctly and once not.

**After**

The panel was removed entirely. Its purpose — making agent outputs from direct commands persistent and revisitable — was redirected to the Insights page instead:

```
Direct command completes
  → response streams to chat (unchanged)
  → fire-and-forget: save to learning_insights
       { title, content, agent, session_id,
         source: 'direct_command' }

No "output ready" indicator in chat at all.
Full history of agent outputs lives in
/dashboard/insights, browsable by agent
and by time period.
```

This didn't just fix the empty panel — it resolved a *design* question (where should agent outputs live so they're not lost when a chat session ends?) that the broken panel had been a placeholder attempt at answering.

**Eval case:** Case 18 (same category — UI state not reflecting actual system state)

---

## 6. Stream timeout produced no user-visible message

**Symptom:** A Research Agent prompt that triggered a long `web_search` call caused the UI to spin indefinitely. No error, no fallback text, no indication the request had stalled. Users re-submitted — which caused duplicate requests and, in some cases, duplicate commitment emails.

**Before**

```
Network: POST /api/pierre → 200 OK (headers sent immediately)
Stream body: [empty — connection closed after 30s]
Console: ReadableStream closed unexpectedly
UI: Shows spinner indefinitely, no error shown
```

**Root cause:** `withAgentFallback()` catches the 30s timeout and returns a fallback string — but it *returns* it to the caller, which expected to write it into an open SSE stream. By the time the fallback was available, the stream writer was either already closed or was writing to dead air (200 already sent, body empty). The error from the write attempt was swallowed. The client never received any data.

**After**

```
Network: POST /api/pierre → 200 OK
Stream body:
  data: {"type":"thinking","content":"Searching the web..."}
  data: {"type":"error","content":"Research timed out — Pierre is answering directly."}
  data: {"type":"response","content":"The UK B2B payroll market..."}
UI: Error notice displayed briefly, then Pierre's direct response shown
```

**Fix:** The stream writer is now passed into `withAgentFallback` as a second argument. On timeout, it writes the fallback message directly to the open stream before returning, ensuring the client always receives at least one visible message before the stream closes. The fallback writes to the stream first, returns the string second — both paths are covered.

```typescript
async function withAgentFallback(
  agentName: string,
  fn: () => Promise<AgentOutput>,
  writer: StreamWriter,           // ← added
  timeoutMs = 30000
): Promise<AgentOutput> {
  try {
    return await Promise.race([fn(), timeoutOf(timeoutMs)])
  } catch (err) {
    const fallbackMsg = `${agentName} timed out. Pierre will handle this directly.`
    await writer.write(fallbackMsg)   // ← write to live stream
    return { response: fallbackMsg, agent_used: 'Pierre', tools_used: [], requires_approval: false }
  }
}
```

**Eval case:** Case 19

---

## The pattern across all six

Every one of these bugs has the same shape: **a layer that ran correctly produced a correct answer, and a different layer downstream silently discarded or misinterpreted it.** The classifier said TRANSCRIPT — discarded. The agent detector said `customer_service` — discarded by a key mismatch. The extraction ran and wrote good data — discarded by a UI with no rendering path for it. The fallback string existed — discarded because the stream writer wasn't in scope.

None of these would show up in a unit test of the component that "worked correctly." They only show up when you test the *seam* between two components — which is exactly what the eval cases in this repo are designed to do.
