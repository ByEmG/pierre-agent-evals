# How I turned production AI workflow failures into repeatable tests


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

