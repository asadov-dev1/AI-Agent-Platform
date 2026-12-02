'use client';

import { useSearchParams } from 'next/navigation';
import { useState, type FormEvent, type ReactElement } from 'react';

import { submitContact } from '@/lib/api/public';

const KINDS = [['contact', 'General'], ['support', 'Support'], ['sales', 'Sales / enterprise'], ['feedback', 'Feedback'], ['security', 'Security report']] as const;

export function ContactForm(): ReactElement {
  const params = useSearchParams();
  const initial = KINDS.some(([k]) => k === params.get('kind')) ? params.get('kind')! : 'contact';
  const [form, setForm] = useState({ kind: initial, name: '', email: '', subject: '', message: '', website: '' });
  const [state, setState] = useState<'idle' | 'sending' | 'sent'>('idle');
  const [error, setError] = useState<string | null>(null);
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setState('sending');
    try {
      await submitContact(form);
      setState('sent');
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The message could not be sent.');
      setState('idle');
    }
  };

  if (state === 'sent') return <div className="mk-card" role="status"><h2 className="mk-h3">Thank you — message received.</h2><p className="mk-muted">The team will reply to {form.email}.</p></div>;

  return (
    <form className="mk-form mk-card" onSubmit={onSubmit} noValidate={false}>
      <label>Topic<select value={form.kind} onChange={set('kind')}>{KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
      <label>Name<input required maxLength={120} value={form.name} onChange={set('name')} autoComplete="name" /></label>
      <label>Email<input required type="email" maxLength={254} value={form.email} onChange={set('email')} autoComplete="email" /></label>
      <label>Subject<input required minLength={3} maxLength={200} value={form.subject} onChange={set('subject')} /></label>
      <label>Message<textarea required minLength={10} maxLength={5000} rows={6} value={form.message} onChange={set('message')} /></label>
      <label className="mk-hp" aria-hidden="true">Website<input tabIndex={-1} autoComplete="off" value={form.website} onChange={set('website')} /></label>
      {form.kind === 'security' ? <p className="mk-small mk-muted">Do not include live credentials or other users’ data in a report.</p> : null}
      {error ? <p className="mk-alert" role="alert">{error}</p> : null}
      <button className="mk-btn mk-btn-primary" type="submit" disabled={state === 'sending'}>{state === 'sending' ? 'Sending…' : 'Send message'}</button>
    </form>
  );
}
