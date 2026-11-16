import type { CodeProject, CodeTask, Finding, Review, TreeEntry, Verdict } from '@/types/code';

export type DiffLineKind = 'add' | 'del' | 'ctx' | 'hunk';
export interface DiffLine { kind: DiffLineKind; text: string; oldNo: number | null; newNo: number | null }
export interface DiffFile { path: string; status: 'A' | 'M' | 'D'; additions: number; deletions: number; lines: DiffLine[] }

/** Parses `git diff` unified output into files and numbered lines for the viewer. */
export function parseUnifiedDiff(diff: string): DiffFile[] {
  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  let oldNo = 0;
  let newNo = 0;
  let inHunk = false;
  for (const raw of diff.split('\n')) {
    if (raw.startsWith('diff --git ')) {
      const m = /^diff --git a\/(.+) b\/(.+)$/.exec(raw);
      current = { path: m ? m[2] : raw, status: 'M', additions: 0, deletions: 0, lines: [] };
      files.push(current);
      inHunk = false;
    } else if (!current) {
      continue;
    } else if (!inHunk && raw.startsWith('new file mode')) {
      current.status = 'A';
    } else if (!inHunk && raw.startsWith('deleted file mode')) {
      current.status = 'D';
    } else if (raw.startsWith('@@')) {
      const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
      oldNo = m ? Number(m[1]) : 0;
      newNo = m ? Number(m[2]) : 0;
      inHunk = true;
      current.lines.push({ kind: 'hunk', text: raw, oldNo: null, newNo: null });
    } else if (inHunk && raw.startsWith('+')) {
      current.additions += 1;
      current.lines.push({ kind: 'add', text: raw.slice(1), oldNo: null, newNo: newNo++ });
    } else if (inHunk && raw.startsWith('-')) {
      current.deletions += 1;
      current.lines.push({ kind: 'del', text: raw.slice(1), oldNo: oldNo++, newNo: null });
    } else if (inHunk && raw.startsWith(' ')) {
      current.lines.push({ kind: 'ctx', text: raw.slice(1), oldNo: oldNo++, newNo: newNo++ });
    }
  }
  return files;
}

export function sortTree(entries: TreeEntry[]): TreeEntry[] {
  return [...entries].sort((a, b) => (a.type === b.type ? a.name.localeCompare(b.name) : a.type === 'dir' ? -1 : 1));
}

export const SEVERITY_ORDER: Finding['severity'][] = ['critical', 'high', 'medium', 'low', 'info'];

export function countBySeverity(findings: Finding[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const f of findings) out[f.severity] = (out[f.severity] ?? 0) + 1;
  return out;
}

export const VERDICT_LABEL: Record<Verdict, string> = {
  clean: 'No blocking issues',
  attention: 'Needs attention',
  blocked: 'Blocked by critical/high findings',
};

export const isTaskOpen = (task: CodeTask): boolean => ['draft', 'running', 'ready', 'failed'].includes(task.status);
export const agentsWorking = (task: CodeTask): boolean => task.run_status === 'running';
export const isRunLive = (task: CodeTask): boolean => ['queued', 'running', 'planned', 'paused'].includes(task.run_status ?? '');

/** The review that matches the diff the user is looking at, if any. */
export function reviewMatches(review: Review | undefined, diffSha: string | undefined): boolean {
  return !!review && !!diffSha && review.diff_sha256 === diffSha;
}

export interface ApprovalNeeds { sensitive: boolean; blocking: boolean }
export function approvalNeeds(review: Review | undefined): ApprovalNeeds {
  const findings = review?.findings ?? [];
  return {
    sensitive: findings.some((f) => f.category === 'sensitive'),
    blocking: findings.some((f) => f.severity === 'critical' || f.severity === 'high'),
  };
}

export function projectBusy(project: CodeProject): boolean {
  return project.status === 'cloning' || project.index_status === 'indexing';
}

export const shortSha = (sha: string | null | undefined): string => (sha ? sha.slice(0, 8) : '—');

/** Only http(s) links are rendered as links (pull request URLs come from a provider response). */
export function safeHttpUrl(value: string | undefined | null): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : null;
  } catch {
    return null;
  }
}
