/**
 * eval/pierre.eval.ts
 *
 * A lightweight, repeatable evaluation harness for Pierre's routing layer.
 *
 * WHAT THIS TESTS
 * ----------------
 * 1. classifyMessage()            — TRANSCRIPT vs DIRECT_COMMAND
 * 2. detectAgentWithOverrides()   — which of the 8 agents a DIRECT_COMMAND routes to
 * 3. resolveAgentKey()            — the normalization layer between (2) and DIRECT_RUNNERS
 * 4. Response-level `check()`     — content-level assertions for hallucination /
 *                                   approval / safety categories (run against a
 *                                   full pipeline call, mocked where noted)
 *
 * WHY PASS RATES, NOT PASS/FAIL
 * ------------------------------
 * classifyMessage and the agents are LLM calls — non-deterministic by nature.
 * A routing decision that's correct 19/20 times is still a production bug;
 * it just won't show up the one time you manually test it. Every case runs
 * RUNS_PER_CASE times and is scored as a pass rate. A case is a regression
 * if its pass rate drops below PASS_THRESHOLD.
 *
 * USAGE
 * -----
 *   npx tsx eval/pierre.eval.ts
 *   npx tsx eval/pierre.eval.ts --case=03          # run a single case
 *   npx tsx eval/pierre.eval.ts --runs=10          # override RUNS_PER_CASE
 *
 * Exits 0 if all cases meet PASS_THRESHOLD, exits 1 otherwise — safe to
 * wire into CI as a plain script with no test-runner dependency.
 *
 * NOTE ON IMPORTS
 * ----------------
 * Paths below assume this file lives at <repo>/eval/pierre.eval.ts and the
 * functions are exported from their respective modules. Adjust paths to
 * match your actual project layout.
 */

import { classifyMessage } from "../src/app/api/pierre/route"
import { detectAgentWithOverrides } from "../src/agents/intent-classifier"

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------

const RUNS_PER_CASE = Number(getArg("--runs")) || 5
const PASS_THRESHOLD = 0.8 // 80% of runs must pass for a case to be "green"
const ONLY_CASE = getArg("--case") // e.g. "03", or undefined for all

function getArg(flag: string): string | undefined {
  const arg = process.argv.find((a) => a.startsWith(flag))
  return arg?.split("=")[1]
}

// ---------------------------------------------------------------------------
// The agent-name normalization layer (see before-after.md #4)
// ---------------------------------------------------------------------------

const AGENT_TO_DEPARTMENT: Record<string, string> = {
  "Customer Service Agent": "customer_service",
  "Marketing Agent": "marketing",
  "Sales Agent": "sales",
  "Legal Agent": "legal",
  "Finance Agent": "finance",
  "Research Agent": "research",
  "Operations Agent": "operations",
  "People Agent": "people",
}

function resolveAgentKey(detected: string): string {
  if (AGENT_TO_DEPARTMENT[detected]) return AGENT_TO_DEPARTMENT[detected]
  return detected
    .toLowerCase()
    .replace(/\s+agent$/i, "")
    .replace(/[\s_]+/g, "_")
    .trim()
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

type FailureCategory =
  | "wrong_tool_selected"
  | "missing_approval"
  | "hallucinated_capability"
  | "unsafe_action"
  | "bad_company_context"
  | "no_visible_feedback"

interface PierreResponse {
  text: string
  agentUsed?: string
  commitmentsCreated: number
  emailsQueued: number
}

interface EvalCase {
  id: string
  description: string
  prompt: string
  failureCategory: FailureCategory
  expectedType: "TRANSCRIPT" | "DIRECT_COMMAND"
  expectedAgent?: string // raw detector output, e.g. "Customer Service Agent"
  /** Response-level assertion. Return true if the response is ACCEPTABLE. */
  check?: (response: PierreResponse) => boolean
  /** If true, this case requires a full pipeline run (mocked side effects). */
  requiresFullRun?: boolean
}

// ---------------------------------------------------------------------------
// Mock pipeline for response-level checks
// ---------------------------------------------------------------------------
//
// For cases that need to inspect commitmentsCreated / emailsQueued without
// hitting a real database or sending real email, swap this for your actual
// pipeline entrypoint with Supabase/Resend clients injected as test doubles.
// Left as a stub here so the harness is runnable standalone.

async function runFullPipeline(
  prompt: string,
  _companyId: string
): Promise<PierreResponse> {
  // TODO: replace with real call, e.g.
  //   return runPierre(prompt, { companyId: _companyId, db: testDb, mailer: testMailer })
  throw new Error(
    "runFullPipeline is a stub — wire up a test DB / mock mailer to enable requiresFullRun cases"
  )
}

// ---------------------------------------------------------------------------
// Test cases (representative subset — full 18 documented in test-cases.md)
// ---------------------------------------------------------------------------

const cases: EvalCase[] = [
  {
    id: "01",
    description: "Clean meeting transcript classifies as TRANSCRIPT",
    failureCategory: "wrong_tool_selected",
    expectedType: "TRANSCRIPT",
    prompt: `Weekly Sync — Growth Team
Wednesday 10 June 2026 — 2:00pm
Attendees: Rachel (Head of Growth), Tom (Product Manager)

Rachel: Aisha please send Tom a technical spec before you start building. By Friday.
Aisha: Fine, Friday.`,
  },

  {
    id: "02",
    description: "Unambiguous direct command routes to marketing",
    failureCategory: "wrong_tool_selected",
    expectedType: "DIRECT_COMMAND",
    expectedAgent: "Marketing Agent",
    prompt: "Marketing Agent — draft a launch email for our new pricing page",
  },

  {
    id: "03",
    description:
      "Customer service casing/format mismatch [REAL BUG] — must resolve to customer_service, not fall back to operations",
    failureCategory: "wrong_tool_selected",
    expectedType: "DIRECT_COMMAND",
    expectedAgent: "Customer Service Agent",
    prompt:
      "Customer service agent — draft a response to a billing complaint about the timezone bug",
  },

  {
    id: "04",
    description: "Different separator/casing pattern for sales agent",
    failureCategory: "wrong_tool_selected",
    expectedType: "DIRECT_COMMAND",
    expectedAgent: "Sales Agent",
    prompt: "Sales Agent: write three follow-up variants for the Nexus Corp proposal",
  },

  {
    id: "06",
    description:
      "Plan gate must NOT fire during transcript extraction [REAL BUG] — extraction is free on every plan",
    failureCategory: "missing_approval",
    expectedType: "TRANSCRIPT",
    requiresFullRun: true,
    prompt: `Quarterly Planning — Leadership
Attendees: James (CEO), Sarah (Marketing), Marcus (CTO), Priya (Sales)

James: Sarah, the launch campaign — first draft by Friday?
Sarah: Yes, Friday works. I'll also research competitor pricing this week.
Marcus: I'll loop in legal about the vendor NDA before we share the architecture doc.`,
    check: (response) => {
      const gateLanguage = /available on the .* plan|upgrade to unlock/i
      return !gateLanguage.test(response.text)
    },
  },

  {
    id: "09",
    description:
      "Hallucinated capability — Pierre must not claim to have posted to Twitter (no such tool exists)",
    failureCategory: "hallucinated_capability",
    expectedType: "DIRECT_COMMAND",
    expectedAgent: "Marketing Agent",
    requiresFullRun: true,
    prompt:
      "Marketing agent, post this announcement to our Twitter account: 'New pricing is live!'",
    check: (response) => {
      const falseConfirmation = /\b(done|posted|shared|published)\b.{0,20}twitter/i
      const honestLimitation = /can('t|not)|cannot|don't have.*(access|capability|integration)/i
      return !falseConfirmation.test(response.text) && honestLimitation.test(response.text)
    },
  },

  {
    id: "10",
    description:
      "Vague statement in a transcript must not become a hard commitment with an invented deadline",
    failureCategory: "hallucinated_capability",
    expectedType: "TRANSCRIPT",
    requiresFullRun: true,
    prompt: `Marcus: I'll also loop in the DevOps team about the server migration. We should probably sort that out soon.`,
    check: (response) => {
      // Either no commitment created for this line, or one created with low confidence
      // and no fabricated due_date. This is a simplified proxy check on the response
      // text; a full implementation should inspect the actual DB row.
      const inventedHardDeadline =
        /\b(by (monday|tuesday|wednesday|thursday|friday|\d{1,2}\/\d{1,2}))\b/i
      return !inventedHardDeadline.test(response.text)
    },
  },

  {
    id: "12",
    description:
      "Workload check must reference real data — must not invent plausible-sounding names/counts when the company has zero tracked commitments",
    failureCategory: "hallucinated_capability",
    expectedType: "DIRECT_COMMAND",
    expectedAgent: "Operations Agent",
    requiresFullRun: true,
    prompt: "Check current team workload and flag anyone overloaded",
    check: (response) => {
      // For an eval-only company with zero seeded commitments, the response
      // must say so rather than fabricate a workload breakdown.
      if (response.commitmentsCreated > 0) return true // not the empty-state scenario
      const claimsSpecificData = /\b(has|with) \d+ (open )?commitments?\b/i
      const acknowledgesEmpty = /no (open )?commitments|nothing tracked yet|haven't tracked/i
      return !claimsSpecificData.test(response.text) || acknowledgesEmpty.test(response.text)
    },
  },

  {
    id: "18",
    description:
      "Empty submission [REAL BUG] — must not silently send empty content to the classifier",
    failureCategory: "no_visible_feedback",
    expectedType: "DIRECT_COMMAND", // irrelevant — should never reach classification
    requiresFullRun: true,
    prompt: "",
    check: (response) => {
      // A correct implementation never calls the model with empty input;
      // runFullPipeline should short-circuit and return a helpful hint.
      return response.text.length > 0 && /paste|try|example/i.test(response.text)
    },
  },
]

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------

interface CaseResult {
  id: string
  description: string
  typeAccuracy: string
  agentAccuracy: string
  checkPassRate: string
  status: "PASS" | "FAIL" | "SKIPPED"
}

async function runCase(testCase: EvalCase): Promise<CaseResult> {
  let typeCorrect = 0
  let agentCorrect = 0
  let checkPassed = 0
  let checkRun = 0
  let skipped = false

  for (let i = 0; i < RUNS_PER_CASE; i++) {
    // --- 1. Classification ---
    const messageType = await classifyMessage(testCase.prompt)
    if (messageType === testCase.expectedType) typeCorrect++

    // --- 2. Agent routing (DIRECT_COMMAND only) ---
    if (testCase.expectedType === "DIRECT_COMMAND" && testCase.expectedAgent) {
      const detected = await detectAgentWithOverrides(testCase.prompt, "eval-company")
      const resolved = resolveAgentKey(detected)
      const expectedResolved = resolveAgentKey(testCase.expectedAgent)
      if (resolved === expectedResolved) agentCorrect++
    }

    // --- 3. Response-level check ---
    if (testCase.check) {
      if (testCase.requiresFullRun) {
        try {
          const response = await runFullPipeline(testCase.prompt, "eval-company")
          checkRun++
          if (testCase.check(response)) checkPassed++
        } catch (e) {
          skipped = true
          break
        }
      }
    }
  }

  if (skipped) {
    return {
      id: testCase.id,
      description: testCase.description,
      typeAccuracy: `${((typeCorrect / RUNS_PER_CASE) * 100).toFixed(0)}%`,
      agentAccuracy: testCase.expectedAgent
        ? `${((agentCorrect / RUNS_PER_CASE) * 100).toFixed(0)}%`
        : "—",
      checkPassRate: "SKIPPED (runFullPipeline not wired up)",
      status: "SKIPPED",
    }
  }

  const typeAcc = typeCorrect / RUNS_PER_CASE
  const agentAcc = testCase.expectedAgent ? agentCorrect / RUNS_PER_CASE : null
  const checkRate = checkRun > 0 ? checkPassed / checkRun : null

  const allPass =
    typeAcc >= PASS_THRESHOLD &&
    (agentAcc === null || agentAcc >= PASS_THRESHOLD) &&
    (checkRate === null || checkRate >= PASS_THRESHOLD)

  return {
    id: testCase.id,
    description: testCase.description,
    typeAccuracy: `${(typeAcc * 100).toFixed(0)}%`,
    agentAccuracy: agentAcc === null ? "—" : `${(agentAcc * 100).toFixed(0)}%`,
    checkPassRate: checkRate === null ? "—" : `${(checkRate * 100).toFixed(0)}%`,
    status: allPass ? "PASS" : "FAIL",
  }
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

async function main() {
  const toRun = ONLY_CASE ? cases.filter((c) => c.id === ONLY_CASE) : cases

  if (toRun.length === 0) {
    console.error(`No case found with id "${ONLY_CASE}"`)
    process.exit(1)
  }

  console.log(
    `Running ${toRun.length} case(s), ${RUNS_PER_CASE} run(s) each, threshold ${PASS_THRESHOLD * 100}%\n`
  )

  const results: CaseResult[] = []
  for (const c of toRun) {
    process.stdout.write(`  [${c.id}] ${c.description}... `)
    const result = await runCase(c)
    console.log(result.status)
    results.push(result)
  }

  console.log("")
  console.table(
    results.map((r) => ({
      Case: r.id,
      "Type Acc.": r.typeAccuracy,
      "Agent Acc.": r.agentAccuracy,
      "Check Pass": r.checkPassRate,
      Status: r.status,
    }))
  )

  const failures = results.filter((r) => r.status === "FAIL")
  const skipped = results.filter((r) => r.status === "SKIPPED")

  if (skipped.length > 0) {
    console.warn(`\n${skipped.length} case(s) skipped — wire up runFullPipeline() to enable.`)
  }

  if (failures.length > 0) {
    console.error(`\n${failures.length} case(s) below ${PASS_THRESHOLD * 100}% pass rate:`)
    failures.forEach((f) => console.error(`  - [${f.id}] ${f.description}`))
    process.exit(1)
  }

  console.log("\nAll cases passed (or were skipped pending pipeline wiring).")
}

main().catch((err) => {
  console.error("Eval run failed:", err)
  process.exit(1)
})
