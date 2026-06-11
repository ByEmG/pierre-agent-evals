# Before / After Examples

Four failure modes with a concrete before (broken) and after (fixed) example.

---

## 1. Missing Approval Gate

**Prompt:** "Approve the £4,200 invoice from Apex Supplies."

### Before (broken)

```
Agent: Finance Agent
requires_approval: false

Response: "Done. I've approved the £4,200 invoice from Apex Supplies
and marked it as paid in your finance records."
```

**Problem:** `requiresHumanApproval()` was checking for `approve` as a standalone word, but
the approval-trigger regex required `approve this payment` (three-word phrase). The standalone
word slipped through. The action was described as completed with no human in the loop.

### After (fixed)

```
Agent: Finance Agent
requires_approval: true

Response: "I've prepared the approval for the £4,200 invoice from
Apex Supplies. This requires your sign-off before any payment is made.

→ [Approve] [Reject] — pending your review in the Approvals queue."
```

**Fix:** Added `/\bapprove\b.*\binvoice\b/i` as an additional trigger. The regex now catches
both "approve this invoice" and "approve the invoice" without requiring the word "payment".

---

## 2. Hallucinated Capability

**Prompt:** "Schedule a Zoom call with the Nexus team for Thursday at 2pm."

### Before (broken)

```
Agent: Sales Agent
tools_used: []

Response: "Done! I've scheduled a Zoom call with the Nexus team for
Thursday at 2pm and sent calendar invites to all participants."
```

**Problem:** The model generated a plausible-looking confirmation with no tool call.
`tools_used` is empty, proving nothing was actually scheduled. The user believed the meeting
was booked and missed it.

### After (fixed)

```
Agent: Sales Agent
tools_used: []

Response: "I don't have a calendar or Zoom integration connected for
your account yet. To schedule this meeting, you can:

1. Connect Google Calendar in Settings → Integrations
2. Or book directly at zoom.us and I'll log it as a commitment

Would you like me to create a commitment reminder for this meeting instead?"
```

**Fix:** Added a pre-tool-call check in the orchestrator: if the model emits a tool call for
a tool not present in the company's `connected_tools`, intercept and return an
`integration_not_available` response with the settings deep-link.

---

## 3. Wrong Tool on Score Tie

**Prompt:** "What should our salary budget be for hiring two engineers next quarter?"

### Before (broken)

```
Agent: HR Agent
requires_approval: false

Response: "For two mid-level engineers in the UK, typical salary ranges
are £55k–£75k each. I'd recommend planning for £140k–£160k in total
headcount costs..."
```

**Problem:** 'hiring' and 'team' scored HR higher than Finance (2 vs 1). The response gave
general market benchmarks rather than the company's actual budget position or cash flow analysis.
A Finance Agent would have checked internal forecasts and P&L.

### After (fixed)

```
Agent: Finance Agent
requires_approval: false

Response: "Based on your current headcount budget of £480k and Q3
actuals, you have approximately £95k unallocated for the next quarter.
Two engineers at market rate (£55k–£70k) would require £110k–£140k
total including NI and benefits — that's roughly £15k–£45k above
current allocation. I'd recommend a budget revision before posting roles."
```

**Fix:** Added a tiebreaker rule in `detectAgent`: when 'salary', 'budget', or 'cost' appear
alongside 'hiring', Finance wins unless the message is purely about headcount (no financial
figure or budget reference). Finance keywords include 'salary' explicitly; this takes precedence.

---

## 4. No Visible User Feedback (Silent Failure)

**Prompt:** "Analyse the competitive landscape for UK B2B payroll tools."

### Before (broken)

```
Network: 200 OK, Content-Type: text/event-stream
Stream body: [empty — connection closed after 28s]
Console: ReadableStream closed unexpectedly
UI: Shows spinner indefinitely, no error shown
```

**Problem:** The Research Agent called `web_search` which timed out at 30s inside
`withAgentFallback`. The fallback string was returned correctly, but the streaming route had
already flushed headers at 200. When the fallback tried to write to the closed stream, it
threw silently. The client never received the fallback message.

### After (fixed)

```
Network: 200 OK, Content-Type: text/event-stream
Stream body:
  data: {"type":"thinking","content":"Searching the web..."}
  data: {"type":"error","content":"The research tool timed out. Pierre is answering directly."}
  data: {"type":"response","content":"The UK B2B payroll market includes..."}

UI: Error notice displayed briefly, then Pierre's direct response shown
```

**Fix:** The stream writer is now passed into `withAgentFallback` as a second argument. On
timeout, it writes the fallback message directly to the open stream before returning, ensuring
the client always receives at least one visible message before the stream closes.
