export type CodeProjectStatus = 'cloning' | 'ready' | 'failed';
export type CodeIndexStatus = 'none' | 'indexing' | 'ready' | 'failed';
export type CodeTaskKind = 'change' | 'bugfix' | 'refactor' | 'optimize' | 'document' | 'explain';
export type Verdict = 'clean' | 'attention' | 'blocked';
export type RunProfile = 'python_unittest' | 'python_compile' | 'python_script' | 'node_script' | 'node_syntax';

export interface GitConnection {
  id: number; provider: 'github' | 'gitlab'; host: string; account_login: string; token_hint: string;
  created_at: string; last_used_at: string | null;
}
export interface RepositoryInfo { path: string; clone_url: string; default_branch: string; private: boolean; can_push: boolean }

export interface Architecture {
  files: number; symbols: number;
  languages: { language: string; files: number; lines: number }[];
  top_level: { path: string; files: number }[];
  entry_points: string[]; manifests: string[]; dependencies: string[];
  central_modules: { path: string; imported_by: number }[];
  tests: { files: number; dirs: string[] };
}

export interface CodeProject {
  id: number; project_id: number; connection_id: number | null; name: string; host: string; repo_path: string;
  default_branch: string; can_push: boolean; status: CodeProjectStatus; error: string | null; base_commit: string | null;
  index_status: CodeIndexStatus; index_error: string | null; indexed_commit: string | null; indexed_at: string | null;
  file_count: number; symbol_count: number; chunk_count: number; embedded_chunks: number;
  architecture: Architecture | null; created_at: string;
}

export interface TreeEntry { name: string; path: string; type: 'dir' | 'file'; size: number | null }
export interface FileContent { path: string; content: string; size: number; language: string | null }

export interface SearchHit { path: string; start_line: number; end_line: number; snippet: string; match: 'semantic' | 'text'; score: number | null }
export interface SymbolInfo { name: string; qualname: string; kind: string; path: string; line: number; end_line: number; signature: string; doc: string }
export interface Trace {
  name: string; definitions: SymbolInfo[]; callers: { path: string; line: number; container: string }[];
  callees: string[]; approximate: boolean;
}
export interface Dependencies {
  path: string; imports: { module: string; path: string | null; internal: boolean; line: number }[];
  imported_by: string[]; symbols: SymbolInfo[];
}

export interface PullRequestState {
  status?: string; title?: string; body?: string; base?: string; head?: string; url?: string; number?: number;
  draft?: boolean; error?: string | null; pushed_commit?: string;
}
export interface CodeTask {
  id: number; code_project_id: number; run_id: number | null; title: string; description: string; branch: string;
  base_commit: string; head_commit: string | null; status: 'draft' | 'running' | 'ready' | 'failed' | 'published' | 'discarded';
  run_status: string | null; error: string | null; summary: string | null; review_verdict: Verdict | null;
  approved_commit: string | null; approved_at: string | null; approved_acknowledged: string[];
  pull_request: PullRequestState | null; dirty: boolean; created_at: string; updated_at: string;
}

export interface ChangedFile { status: string; path: string; sensitive: boolean }
export interface TaskDiff {
  base_commit: string; head_commit: string; dirty: boolean; diff: string; truncated: boolean;
  files: ChangedFile[]; additions: number; deletions: number; diff_sha256: string;
}

export interface Finding { severity: 'critical' | 'high' | 'medium' | 'low' | 'info'; category: string; rule: string; message: string; path: string | null; line: number | null; source: string }
export interface Review {
  id: number; task_id: number; verdict: Verdict; summary: string; findings: Finding[];
  tests: { head?: { status: string; exit_code: number | null }; base?: { status: string; exit_code: number | null }; note?: string } | null;
  reviewer_model: string | null; reviewer_note: string | null; head_commit: string; diff_sha256: string; created_at: string;
}

export interface CodeCommand {
  id: number; task_id: number; sandbox_id: number | null; profile: RunProfile; description: string;
  requested_by: 'user' | 'agent'; status: string | null; exit_code: number | null; stdout: string | null;
  stderr: string | null; created_at: string;
}
