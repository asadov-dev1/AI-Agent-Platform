import { apiRequest } from '@/lib/api/client';

export interface PublicConfig {
  registration_mode: 'open' | 'closed';
  registration_message: string;
  maintenance: boolean;
  maintenance_message: string;
  announcement: { level: 'info' | 'warning' | 'critical'; message: string; audience: 'public' | 'app' | 'both' } | null;
  features: Record<string, boolean>;
}

export interface PublicPlan {
  key: string;
  name: string;
  description: string;
  scope: string;
  price_cents_month: number;
  price_cents_year: number;
  currency: string;
  min_seats: number;
  max_seats: number | null;
  trial_days: number;
  self_serve: boolean;
  limits: Record<string, unknown>;
  features: Record<string, unknown>;
  purchasable: boolean;
}

export interface DemoWorkspace {
  simulated: true;
  workspace: { name: string; plan: string };
  projects: { id: number; name: string; description: string; files: number; members: number }[];
  agents: { key: string; name: string; summary: string; tools: string[] }[];
  conversations: { id: number; title: string; agent: string; messages: { role: string; content: string }[] }[];
  workflows: { id: number; name: string; trigger: string; steps: string[]; last_run: string }[];
  goal_run: { goal: string; status: string; steps: { title: string; status: string }[] };
  usage: { tokens_this_month: number; runs_this_month: number; approvals_pending: number };
}

export interface DemoReply {
  simulated: true;
  agent: string;
  reply: string;
  echo: string;
  steps: { stage: string; detail: string }[];
}

export const getPublicConfig = () => apiRequest<PublicConfig>('/api/v1/public/config');
export const getPublicPlans = () => apiRequest<PublicPlan[]>('/api/v1/public/plans');
export const submitContact = (payload: { kind: string; name: string; email: string; subject: string; message: string; website?: string }) =>
  apiRequest<{ status: string }>('/api/v1/public/contact', { method: 'POST', json: payload });
export const getDemoWorkspace = () => apiRequest<DemoWorkspace>('/api/v1/demo/workspace');
export const sendDemoChat = (agent: string, message: string) =>
  apiRequest<DemoReply>('/api/v1/demo/chat', { method: 'POST', json: { agent, message } });

export interface PublishedContent { slug: string; title: string; summary: string; published_at: string }
export interface PublishedPage extends PublishedContent { body: string; version: number }
export const getPublishedContent = (kind: 'docs' | 'changelog') => apiRequest<PublishedContent[]>(`/api/v1/public/content/${kind}`);
export const getPublishedPage = (kind: 'docs' | 'changelog', slug: string) =>
  apiRequest<PublishedPage>(`/api/v1/public/content/${kind}/${encodeURIComponent(slug)}`);
