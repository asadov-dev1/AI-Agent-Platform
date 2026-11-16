export type BrowserActionStatus = 'queued' | 'running' | 'completed' | 'failed' | 'blocked' | 'cancelled' | 'timed_out';

export interface BrowserStatus { enabled: boolean; allowed_domains: string[]; max_steps: number }

export interface BrowserSession {
  id: number; project_id: number; name: string; status: 'active' | 'closed'; scope_key: string | null;
  current_url: string | null; title: string | null; allowed_domains: string[]; action_count: number;
  expires_at: string; created_at: string; closed_at: string | null;
}

export interface BrowserElement {
  ref: string; tag: string; type?: string; text?: string; label?: string; placeholder?: string; name?: string;
  href?: string; is_submit?: boolean; form_method?: string; in_viewport?: boolean;
}

export interface BrowserStepResult { action: string; ok: boolean; detail?: string; text?: string; sensitive?: string | null }

export interface BrowserAction {
  id: number; session_id: number; sandbox_id: number | null; approval_id: number | null;
  requested_by: 'user' | 'agent' | 'workflow'; status: BrowserActionStatus; steps: Record<string, unknown>[];
  sensitive_category: string | null; results: BrowserStepResult[]; violations: string[];
  error_code: string | null; error: string | null; url: string | null; title: string | null;
  has_screenshot: boolean; created_at: string; completed_at: string | null;
  page_text?: string | null; elements?: BrowserElement[];
}

export type BrowserStepInput =
  | { action: 'navigate'; url: string }
  | { action: 'click'; ref: string }
  | { action: 'fill'; ref: string; text: string; submit?: boolean }
  | { action: 'select'; ref: string; text: string }
  | { action: 'press'; key: string }
  | { action: 'scroll'; direction: 'up' | 'down' }
  | { action: 'extract'; ref?: string };
