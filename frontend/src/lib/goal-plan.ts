import type { RunDecision, WorkflowRun, WorkflowStepDef } from '@/types/platform';

const STEP_ID = /^[a-z][a-z0-9_]{0,31}$/;
const PLACEHOLDER = /\{\{\s*([^{}]*?)\s*\}\}/g;
const STEP_REF = /^steps\.([a-z][a-z0-9_]{0,31})\.output$/;

/** A free, valid step id derived from a title ("Fetch data" -> fetch_data). */
export function nextStepId(existing: readonly string[], title = 'step'): string {
  const base = (title.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'step').replace(/^[^a-z]+/, 's').slice(0, 28);
  if (!existing.includes(base)) return base;
  for (let n = 2; n < 1000; n += 1) {
    const candidate = `${base}_${n}`;
    if (!existing.includes(candidate)) return candidate;
  }
  return `${base}_x`;
}

/**
 * Mirrors the server's WorkflowDefinition rules so the editor can explain a
 * problem before saving. The server remains the authority; this is a
 * convenience, never a security check.
 */
export function validatePlan(steps: readonly WorkflowStepDef[], maxSteps = 50): string | null {
  if (steps.length === 0) return 'A plan needs at least one step.';
  if (steps.length > maxSteps) return `A plan can have at most ${maxSteps} steps.`;
  const ids = steps.map((s) => s.id);
  for (const step of steps) {
    if (!STEP_ID.test(step.id)) return `Step id "${step.id}" must be lowercase letters, digits or underscores.`;
    if (!step.agent_id) return `Step "${step.name || step.id}" needs an agent.`;
    if (!step.prompt.trim()) return `Step "${step.name || step.id}" needs instructions.`;
    for (const dep of step.depends_on) {
      if (dep === step.id || !ids.includes(dep)) return `Step "${step.name || step.id}" depends on unknown step "${dep}".`;
    }
    for (const match of step.prompt.matchAll(PLACEHOLDER)) {
      const key = match[1];
      if (key === 'input') continue;
      const ref = STEP_REF.exec(key);
      if (!ref) return `Step "${step.name || step.id}": unknown placeholder {{${key}}}.`;
      if (!step.depends_on.includes(ref[1])) {
        return `Step "${step.name || step.id}" uses the output of "${ref[1]}" without depending on it.`;
      }
    }
  }
  if (new Set(ids).size !== ids.length) return 'Step ids must be unique.';
  const remaining = new Map(steps.map((s) => [s.id, new Set(s.depends_on)]));
  while (remaining.size > 0) {
    const ready = [...remaining].filter(([, deps]) => deps.size === 0).map(([id]) => id);
    if (ready.length === 0) return 'Step dependencies contain a cycle.';
    ready.forEach((id) => remaining.delete(id));
    remaining.forEach((deps) => ready.forEach((id) => deps.delete(id)));
  }
  return null;
}

/** Removes a step and every reference to it (dependencies and placeholders). */
export function removeStep(steps: readonly WorkflowStepDef[], id: string): WorkflowStepDef[] {
  const placeholder = new RegExp(`\\{\\{\\s*steps\\.${id}\\.output\\s*\\}\\}`, 'g');
  return steps
    .filter((s) => s.id !== id)
    .map((s) => ({
      ...s,
      depends_on: s.depends_on.filter((d) => d !== id),
      prompt: s.prompt.replace(placeholder, '(output of a removed step)'),
    }));
}

/** Groups steps into dependency "waves": steps in one wave can run in parallel. */
export function planWaves(steps: readonly WorkflowStepDef[]): string[][] {
  const waves: string[][] = [];
  const done = new Set<string>();
  let left = [...steps];
  while (left.length > 0) {
    const wave = left.filter((s) => s.depends_on.every((d) => done.has(d))).map((s) => s.id);
    if (wave.length === 0) break; // cyclic: validatePlan reports it
    waves.push(wave);
    wave.forEach((id) => done.add(id));
    left = left.filter((s) => !done.has(s.id));
  }
  return waves;
}

export interface AgentActivity {
  agent_id: string;
  steps: number;
  completed: number;
  failed: number;
  running: number;
  tokens: number;
  avgLatencyMs: number | null;
  reviewsPassed: number;
  reviewsRejected: number;
  handedOffTo: number;
}

/** Per-agent activity of a run: who did what, at what cost, how it was judged. */
export function summarizeAgentActivity(run: Pick<WorkflowRun, 'step_results' | 'decisions'>): AgentActivity[] {
  const byAgent = new Map<string, AgentActivity & { latencies: number[] }>();
  const entry = (agent: string) => {
    let value = byAgent.get(agent);
    if (!value) {
      value = { agent_id: agent, steps: 0, completed: 0, failed: 0, running: 0, tokens: 0, avgLatencyMs: null,
        reviewsPassed: 0, reviewsRejected: 0, handedOffTo: 0, latencies: [] };
      byAgent.set(agent, value);
    }
    return value;
  };
  for (const result of run.step_results) {
    if (result.status === 'pending' || result.status === 'skipped') continue;
    const item = entry(result.agent_id);
    item.steps += 1;
    item.tokens += result.tokens;
    if (result.status === 'completed') item.completed += 1;
    if (result.status === 'failed') item.failed += 1;
    if (result.status === 'running') item.running += 1;
    if (result.latency_ms != null) item.latencies.push(result.latency_ms);
  }
  const owner = new Map(run.step_results.map((r) => [r.id, r.agent_id]));
  for (const d of run.decisions as RunDecision[]) {
    if (d.kind === 'review' && d.step) {
      const agent = owner.get(d.step);
      if (!agent) continue;
      if (d.outcome === 'passed') entry(agent).reviewsPassed += 1;
      if (d.outcome === 'rejected') entry(agent).reviewsRejected += 1;
    }
    if (d.kind === 'redelegation' && typeof d.to_agent === 'string') entry(d.to_agent).handedOffTo += 1;
  }
  return [...byAgent.values()].map(({ latencies, ...rest }) => ({
    ...rest,
    avgLatencyMs: latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : null,
  }));
}

export const isParked = (run: Pick<WorkflowRun, 'status'>) => run.status === 'planned' || run.status === 'paused';
export const isLive = (run: Pick<WorkflowRun, 'status'>) => run.status === 'queued' || run.status === 'running';
export const isFinished = (run: Pick<WorkflowRun, 'status'>) =>
  run.status === 'completed' || run.status === 'failed' || run.status === 'cancelled';
