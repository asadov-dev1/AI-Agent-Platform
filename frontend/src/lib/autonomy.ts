import type { RunDecision } from '@/types/platform';
import type { Milestone, MilestoneInput, VerificationRequirement } from '@/types/autonomy';

export const percent = (value: number | null): string => (value === null ? '—' : `${Math.round(value * 100)}%`);

export function milestoneNeedsAction(m: Milestone): boolean {
  return m.status === 'awaiting_approval' || m.status === 'failed';
}

/** Verification rounds recorded on a run, oldest first: what the checker
 * required, what evidence it accepted and what stayed unmet. */
export interface VerificationRound {
  round: number;
  outcome: string;
  requirements: VerificationRequirement[];
}

export function verificationRounds(decisions: RunDecision[]): VerificationRound[] {
  return decisions
    .filter((d) => d.kind === 'verification' && Array.isArray(d.requirements))
    .map((d) => ({
      round: Number(d.round ?? 1),
      outcome: String(d.outcome),
      requirements: d.requirements as VerificationRequirement[],
    }));
}

export interface ReviewEntry { step: string; round: number; outcome: string; feedback: string }

export function reviewEntries(decisions: RunDecision[]): ReviewEntry[] {
  return decisions
    .filter((d) => d.kind === 'review')
    .map((d) => ({
      step: String(d.step ?? ''), round: Number(d.round ?? 1), outcome: String(d.outcome), feedback: String(d.feedback ?? ''),
    }));
}

export interface RoutingEntry { step: string; model: string; reason: string }

export function routingEntries(decisions: RunDecision[]): RoutingEntry[] {
  return decisions
    .filter((d) => d.kind === 'routing')
    .map((d) => ({ step: String(d.step ?? ''), model: String(d.model ?? ''), reason: String(d.reason ?? '') }));
}

export function fallbackCount(decisions: RunDecision[]): number {
  return decisions.filter((d) => d.kind === 'model_fallback').length;
}

/** Client-side mirror of the server's milestone checks, so the form can
 * explain a problem before the request is sent (the server still decides). */
export function validateMilestones(milestones: MilestoneInput[], max = 12): string | null {
  if (milestones.length === 0) return 'Add at least one milestone.';
  if (milestones.length > max) return `At most ${max} milestones.`;
  const ids = milestones.map((m) => m.id);
  if (new Set(ids).size !== ids.length) return 'Milestone ids must be unique.';
  for (const m of milestones) {
    if (!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(m.id)) return `Milestone id "${m.id}" must be lowercase letters, digits, - or _.`;
    if (m.goal.trim().length < 8) return `Milestone "${m.title || m.id}" needs a goal of at least 8 characters.`;
    for (const d of m.depends_on) {
      if (d === m.id || !ids.includes(d)) return `Milestone "${m.title || m.id}" has an invalid dependency.`;
    }
  }
  const remaining = new Map(milestones.map((m) => [m.id, new Set(m.depends_on)]));
  while (remaining.size) {
    const free = [...remaining].filter(([, deps]) => deps.size === 0).map(([id]) => id);
    if (free.length === 0) return 'Milestone dependencies contain a cycle.';
    free.forEach((id) => remaining.delete(id));
    remaining.forEach((deps) => free.forEach((id) => deps.delete(id)));
  }
  return null;
}

export function slugify(title: string, taken: string[]): string {
  const base = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 28) || 'milestone';
  let candidate = base;
  for (let n = 2; taken.includes(candidate); n += 1) candidate = `${base}-${n}`;
  return candidate;
}
