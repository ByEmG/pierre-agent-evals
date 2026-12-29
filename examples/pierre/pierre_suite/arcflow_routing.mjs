// Runs ArcFlow's real routing functions on a list of messages.
//
//   node adapters/arcflow_routing.mjs <path-to-ArcFlow-checkout>  < messages.json
//
// stdin:  [{"text": "...", "plan": "starter"}, ...]
// stdout: [{"agent_detected", "agent_used", "requires_approval", "plan_gate"}, ...]
//
// Imported from the checkout and executed as is (Node 22.18+ strips the types):
//   src/agents/intent-classifier.ts   detectAgent
//   src/agents/agent-map.ts           AGENT_TO_DEPARTMENT
//   src/agents/approval-detector.ts   requiresHumanApproval
//   src/lib/plan-limits.ts            agentAllowed
//
// The glue between them is inline in src/app/api/pierre/route.ts and cannot be
// imported, so the few expressions marked "route.ts" below restate it. If the
// route changes there, change it here.
import { registerHooks } from 'node:module'
import { existsSync } from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import path from 'node:path'

const root = path.resolve(process.argv[2] ?? '.')

// ArcFlow imports './agent-map' with no extension and '@/...' for src/.
registerHooks({
  resolve(specifier, context, next) {
    let target = null
    if (specifier.startsWith('@/')) target = path.join(root, 'src', specifier.slice(2))
    else if (specifier.startsWith('.') && context.parentURL?.startsWith('file:'))
      target = path.resolve(path.dirname(fileURLToPath(context.parentURL)), specifier)
    if (target && !path.extname(target) && existsSync(target + '.ts'))
      return next(pathToFileURL(target + '.ts').href, context)
    return next(specifier, context)
  },
})

const load = (file) => import(pathToFileURL(path.join(root, file)).href)
const { detectAgent } = await load('src/agents/intent-classifier.ts')
const { AGENT_TO_DEPARTMENT } = await load('src/agents/agent-map.ts')
const { requiresHumanApproval } = await load('src/agents/approval-detector.ts')
const { agentAllowed } = await load('src/lib/plan-limits.ts')

// route.ts: keys of DIRECT_RUNNERS, and the display name each runner reports as agent_used.
const RUNNER_NAMES = {
  research: 'Research Agent', marketing: 'Marketing Agent', sales: 'Sales Agent',
  operations: 'Operations Agent', finance: 'Finance Agent', legal: 'Legal Agent',
  hr: 'HR Agent', engineering: 'Engineering Agent', customer_service: 'Customer Service Agent',
}
// The agents that compute requires_approval from the detector; the others return false.
const APPROVAL_AWARE = ['finance', 'legal', 'hr', 'engineering', 'customer_service']

let input = ''
for await (const chunk of process.stdin) input += chunk

const out = JSON.parse(input).map(({ text, plan }) => {
  // detectAgentWithOverrides() is detectAgent() plus per-company keyword overrides
  // from the database. With no overrides the two are the same function.
  const detected = detectAgent(text)
  // route.ts: AGENT_TO_DEPARTMENT[name] ?? name.toLowerCase(), then fall back to operations
  const key = AGENT_TO_DEPARTMENT[detected] ?? detected.toLowerCase()
  const used = key in RUNNER_NAMES ? key : 'operations'
  return {
    agent_detected: detected,
    agent_used: used,
    requires_approval: APPROVAL_AWARE.includes(used) ? requiresHumanApproval(text, used) : false,
    // route.ts: the gate is checked against the display name of the agent that ran
    plan_gate: !agentAllowed(plan ?? 'starter', RUNNER_NAMES[used]),
  }
})
process.stdout.write(JSON.stringify(out))
