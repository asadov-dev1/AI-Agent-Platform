'use client';

import Link from 'next/link';
import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { getDemoWorkspace, sendDemoChat, type DemoReply, type DemoWorkspace } from '@/lib/api/public';

type Tab = 'chat' | 'projects' | 'agents' | 'workflows' | 'goal';
const TABS: [Tab, string][] = [['chat', 'Chat'], ['projects', 'Projects'], ['agents', 'Agents'], ['workflows', 'Workflows'], ['goal', 'Goal run']];

function AccountOnly({ what }: { what: string }): ReactElement {
  return <span className="mk-lock" title="Requires an account">🔒 {what} — <Link href="/register">requires an account</Link></span>;
}

export function DemoExplorer(): ReactElement {
  const [data, setData] = useState<DemoWorkspace | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>('chat');
  const [conversation, setConversation] = useState(0);
  const [agent, setAgent] = useState('general');
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [log, setLog] = useState<{ user: string; reply: DemoReply }[]>([]);

  useEffect(() => { void getDemoWorkspace().then(setData).catch((e: Error) => setError(e.message || 'The demo is unavailable right now.')); }, []);

  const send = async (event: FormEvent) => {
    event.preventDefault();
    const text = input.trim();
    if (!text) return;
    setSending(true);
    setError(null);
    try {
      const reply = await sendDemoChat(agent, text);
      setLog((l) => [...l, { user: text, reply }]);
      setInput('');
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The demo request failed.');
    } finally {
      setSending(false);
    }
  };

  if (error && !data) return <p className="mk-alert" role="alert">{error}</p>;
  if (!data) return <p className="mk-muted" role="status">Loading demo workspace…</p>;
  const conv = data.conversations[conversation];

  return (
    <div className="mk-demo">
      <div className="mk-demo-banner" role="note"><strong>Demo mode.</strong> Sample data, simulated replies. No models, tools, web requests or purchases are executed. <Link href="/register">Create an account</Link> for the real thing.</div>
      <div className="mk-demo-head">
        <div><strong>{data.workspace.name}</strong> <span className="mk-muted">· {data.workspace.plan}</span></div>
        <div className="mk-muted mk-small">{data.usage.runs_this_month} runs · {data.usage.tokens_this_month.toLocaleString('en-US')} tokens · {data.usage.approvals_pending} approvals pending (sample figures)</div>
      </div>
      <div className="mk-tabs" role="tablist" aria-label="Demo sections">
        {TABS.map(([key, label]) => <button key={key} role="tab" type="button" aria-selected={tab === key} onClick={() => setTab(key)}>{label}</button>)}
      </div>
      <div className="mk-demo-panel" role="tabpanel">
        {tab === 'chat' ? (
          <div className="mk-demo-chat">
            <aside>
              {data.conversations.map((c, i) => <button type="button" key={c.id} aria-pressed={i === conversation} onClick={() => setConversation(i)}>{c.title}<span className="mk-small mk-muted">{c.agent} agent</span></button>)}
            </aside>
            <div>
              {conv.messages.map((m, i) => <div key={i} className={`mk-bubble ${m.role === 'user' ? 'mk-bubble-user' : ''}`}>{m.content}</div>)}
              <hr className="mk-rule" />
              <h3 className="mk-h3">Try a message</h3>
              {log.map((entry, i) => (
                <div key={i}>
                  <div className="mk-bubble mk-bubble-user">{entry.user}</div>
                  <div className="mk-steps-mini">{entry.reply.steps.map((s) => <span key={s.stage} className={s.stage === 'execution' ? 'warn' : 'ok'}>{s.detail}</span>)}</div>
                  <div className="mk-bubble"><span className="mk-sim">Simulated</span> {entry.reply.reply}</div>
                </div>
              ))}
              <form className="mk-demo-input" onSubmit={send}>
                <label className="mk-sr" htmlFor="demo-agent">Agent</label>
                <select id="demo-agent" value={agent} onChange={(e) => setAgent(e.target.value)}>{data.agents.map((a) => <option key={a.key} value={a.key}>{a.name}</option>)}</select>
                <label className="mk-sr" htmlFor="demo-input">Message</label>
                <input id="demo-input" maxLength={500} value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask something (simulated reply)…" />
                <button className="mk-btn mk-btn-primary" type="submit" disabled={sending || !input.trim()}>{sending ? 'Sending…' : 'Send'}</button>
              </form>
              {error ? <p className="mk-alert" role="alert">{error}</p> : null}
              <p className="mk-small"><AccountOnly what="File attachments and real model execution" /></p>
            </div>
          </div>
        ) : null}
        {tab === 'projects' ? <div className="mk-grid mk-grid-3">{data.projects.map((p) => <article key={p.id} className="mk-card"><h3 className="mk-h3">{p.name}</h3><p className="mk-muted">{p.description}</p><p className="mk-small">{p.files} files · {p.members} members</p><AccountOnly what="Upload files" /></article>)}</div> : null}
        {tab === 'agents' ? <div className="mk-grid mk-grid-3">{data.agents.map((a) => <article key={a.key} className="mk-card"><h3 className="mk-h3">{a.name}</h3><p className="mk-muted">{a.summary}</p><p className="mk-small">Tools: {a.tools.join(', ')}</p></article>)}<article className="mk-card"><h3 className="mk-h3">Your own agent</h3><AccountOnly what="Build custom agents" /></article></div> : null}
        {tab === 'workflows' ? <div className="mk-grid mk-grid-2">{data.workflows.map((w) => <article key={w.id} className="mk-card"><h3 className="mk-h3">{w.name}</h3><p className="mk-small mk-muted">{w.trigger}</p><ol className="mk-flow">{w.steps.map((s) => <li key={s}>{s}</li>)}</ol><p className="mk-small">Last run: <span className="mk-sim">{w.last_run.replace('_', ' ')}</span></p><AccountOnly what="Run workflows" /></article>)}</div> : null}
        {tab === 'goal' ? (
          <article className="mk-card"><h3 className="mk-h3">{data.goal_run.goal}</h3>
            <ol className="mk-goal">{data.goal_run.steps.map((s) => <li key={s.title} data-status={s.status}><span className="mk-sim">{s.status}</span> {s.title}</li>)}</ol>
            <AccountOnly what="Start autonomous goals" />
          </article>
        ) : null}
      </div>
    </div>
  );
}
