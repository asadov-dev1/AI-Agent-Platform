'use client';

import { useState, type ReactElement } from 'react';

import { MessageContent } from '@/components/chat/message-content';
import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import {
  saContentCreate, saContentDelete, saContentList, saContentPublish, saContentRestore, saContentRevisions,
  saContentSave, saContentUnpublish, type SaContent, type SaRevision,
} from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

type Draft = { kind: 'docs' | 'changelog'; slug: string; title: string; summary: string; body: string };
const EMPTY: Draft = { kind: 'docs', slug: '', title: '', summary: '', body: '' };

/** Documentation pages and changelog entries: drafts, explicit publishing of
 * a specific version, immutable revision history and restore. The public
 * site serves only the published revision. Markdown is rendered without
 * raw HTML. */
export function SaContentManager({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const list = useLoader((req) => saContentList(req));
  const [editing, setEditing] = useState<SaContent | null>(null);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [revisions, setRevisions] = useState<SaRevision[] | null>(null);
  const [preview, setPreview] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const run = async (fn: () => Promise<void>, ok: string) => {
    setError(null); setNote(null);
    try { await fn(); setNote(ok); await list.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Request failed'); }
  };
  const edit = (entry: SaContent | null) => {
    setEditing(entry); setRevisions(null); setPreview(false);
    setDraft(entry ? { kind: entry.kind, slug: entry.slug, title: entry.title, summary: entry.summary, body: entry.body } : EMPTY);
  };
  const save = () => run(async () => {
    const saved = editing
      ? await saContentSave(r, editing.id, { title: draft.title, summary: draft.summary, body: draft.body, expected_version: editing.version })
      : await saContentCreate(r, draft);
    setEditing(saved);
  }, 'Draft saved as a new version. It is not public until you publish it.');
  const publish = (entry: SaContent, version?: number) => run(async () => { setEditing(await saContentPublish(r, entry.id, version)); }, 'Published.');
  const history = (entry: SaContent) => run(async () => setRevisions(await saContentRevisions(r, entry.id)), 'History loaded.');
  const publicHref = (e: SaContent) => (e.kind === 'docs' ? `/docs/${e.slug}` : '/changelog');

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      {note ? <div className="badge badge-ok" role="status">{note}</div> : null}
      <Card title="Pages" actions={<button type="button" className="button-secondary" onClick={() => edit(null)}>New page</button>}>
        <p className="panel-muted">Published documentation appears under /docs next to the built-in guides; changelog entries appear at the top of /changelog.</p>
        {!list.data ? <Loading /> : list.data.length === 0 ? <Empty>No managed pages yet. Create a documentation page or a changelog entry.</Empty> : (
          <div className="table-scroll"><table className="data-table">
            <thead><tr><th>Kind</th><th>Title</th><th>Slug</th><th>Draft</th><th>Published</th><th>Updated</th><th /></tr></thead>
            <tbody>{list.data.map((e) => (
              <tr key={e.id}>
                <td><Badge value={e.kind} /></td><td>{e.title}</td><td><code>{e.slug}</code></td><td>v{e.version}</td>
                <td>{e.published_version ? <a href={publicHref(e)} target="_blank" rel="noreferrer">v{e.published_version}</a> : 'unpublished'}</td>
                <td>{formatDate(e.updated_at)}</td>
                <td className="panel-row"><button type="button" className="button-quiet" onClick={() => edit(e)}>Edit</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      <Card title={editing ? `Edit “${editing.title}” (draft v${editing.version}${editing.published_version ? `, live v${editing.published_version}` : ', unpublished'})` : 'New page'}>
        <div className="panel-row">
          <label className="field-label">Kind<select className="field-control" disabled={!!editing} value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as Draft['kind'] })}><option value="docs">Documentation</option><option value="changelog">Changelog</option></select></label>
          <label className="field-label">Slug (lowercase, hyphens)<input className="field-control" disabled={!!editing} maxLength={80} pattern="[a-z0-9]+(-[a-z0-9]+)*" value={draft.slug} onChange={(e) => setDraft({ ...draft, slug: e.target.value })} /></label>
        </div>
        <label className="field-label">Title<input className="field-control" maxLength={200} value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></label>
        <label className="field-label">Summary<input className="field-control" maxLength={400} value={draft.summary} onChange={(e) => setDraft({ ...draft, summary: e.target.value })} /></label>
        <label className="panel-row"><input type="checkbox" checked={preview} onChange={(e) => setPreview(e.target.checked)} /> Preview</label>
        {preview ? <div className="sa-content-preview"><MessageContent text={draft.body} /></div> : (
          <label className="field-label">Body (Markdown: headings, lists, code, links)<textarea className="field-control" rows={14} maxLength={100000} value={draft.body} onChange={(e) => setDraft({ ...draft, body: e.target.value })} /></label>
        )}
        <div className="panel-row">
          <button type="button" className="button-primary" disabled={!draft.title || !draft.body || !draft.slug} onClick={() => void save()}>Save draft</button>
          {editing ? <>
            <button type="button" className="button-secondary" onClick={() => confirm({ title: `Publish v${editing.version}?`, body: 'The public site serves this version immediately.', confirmLabel: 'Publish', onConfirm: () => publish(editing) })}>Publish v{editing.version}</button>
            {editing.published_version ? <button type="button" className="button-quiet" onClick={() => confirm({ title: 'Unpublish?', body: 'The page disappears from the public site. History is kept.', confirmLabel: 'Unpublish', onConfirm: () => run(async () => { setEditing(await saContentUnpublish(r, editing.id)); }, 'Unpublished.') })}>Unpublish</button> : null}
            <button type="button" className="button-quiet" onClick={() => void history(editing)}>Version history</button>
            <button type="button" className="button-quiet" onClick={() => confirm({ title: `Delete “${editing.title}”?`, body: 'The page and its whole history are removed permanently.', confirmLabel: 'Delete', danger: true, typeToConfirm: editing.slug, onConfirm: () => run(async () => { await saContentDelete(r, editing.id); edit(null); }, 'Deleted.') })}>Delete</button>
          </> : null}
        </div>
      </Card>
      {editing && revisions ? (
        <Card title="Version history">
          <ol className="sa-model-list">{revisions.map((v) => (
            <li key={v.version} className="panel-row">
              <strong>v{v.version}</strong> <span>{v.title}</span> <span className="panel-muted">{formatDate(v.created_at)}</span>
              {editing.published_version === v.version ? <span className="badge badge-ok">live</span> : (
                <button type="button" className="button-quiet" onClick={() => confirm({ title: `Publish v${v.version}?`, body: 'Rolls the public page to this version.', confirmLabel: 'Publish', onConfirm: () => publish(editing, v.version) })}>Publish this version</button>
              )}
              {v.version !== editing.version ? <button type="button" className="button-quiet" onClick={() => void run(async () => { const e = await saContentRestore(r, editing.id, v.version); edit(e); }, `Restored v${v.version} as a new draft.`)}>Restore as draft</button> : null}
            </li>
          ))}</ol>
        </Card>
      ) : null}
    </div>
  );
}
