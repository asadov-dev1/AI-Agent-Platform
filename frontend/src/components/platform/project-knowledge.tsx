'use client';

import { useId, useRef, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { buildApiUrl } from '@/lib/api/client';
import {
  deleteFile,
  getFileText,
  listFiles,
  reprocessFile,
  searchProjectKnowledge,
  uploadFile,
} from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import { Badge, Card, Empty, ErrorNote, formatBytes, formatDate, Loading } from '@/components/ui/panel';
import type { FileItem, KnowledgeHit } from '@/types/platform';

const IN_PROGRESS = new Set(['uploaded', 'processing']);

function indexSummary(file: FileItem): string {
  if (file.status === 'failed') return 'Not indexed';
  if (IN_PROGRESS.has(file.status)) return 'Indexing…';
  if (!file.has_text) return 'No text to index';
  if (file.chunk_count === 0) return 'Not indexed — reindex to add';
  if (file.embedded_chunks === file.chunk_count) return `${file.chunk_count} passages (semantic + keyword)`;
  if (file.embedded_chunks === 0) return `${file.chunk_count} passages (keyword only)`;
  return `${file.chunk_count} passages (${file.embedded_chunks} semantic)`;
}

/**
 * A project's knowledge base: its documents, their processing and
 * indexing status, search over their content, and management actions.
 * Every permission is enforced by the API; a refused action shows the
 * API's error.
 */
export function ProjectKnowledge({ projectId }: { projectId: number }): ReactElement {
  const { requestAuthenticated, getAccessToken } = useAuth();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState('');
  const [query, setQuery] = useState('');
  const [searching, setSearching] = useState(false);
  const [hits, setHits] = useState<{ query: string; results: KnowledgeHit[] } | null>(null);
  const [preview, setPreview] = useState<{ name: string; text: string; truncated: boolean } | null>(null);
  const { busy, act } = useAction(setError);
  // Documents are processed in the background: refresh while any is in progress.
  const files = useLoader((r) => listFiles(r, projectId), [projectId], 3000);

  const onUpload = async (list: FileList | null) => {
    if (!list || list.length === 0) return;
    setError(null);
    await act(async () => {
      for (const file of Array.from(list)) await uploadFile(requestAuthenticated, projectId, file);
    });
    await files.reload();
    if (input.current) input.current.value = '';
  };

  const onSearch = async (event: FormEvent) => {
    event.preventDefault();
    const q = query.trim();
    if (q.length < 2) return;
    setError(null);
    setSearching(true);
    try {
      setHits(await searchProjectKnowledge(requestAuthenticated, projectId, q));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Search failed.');
    } finally {
      setSearching(false);
    }
  };

  const showText = async (fileId: number, name: string) => {
    setError(null);
    try {
      const result = await getFileText(requestAuthenticated, fileId);
      setPreview({ name, text: result.text, truncated: result.truncated });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not load the text.');
    }
  };

  const download = async (fileId: number, name: string) => {
    // The download needs the bearer token, so it is fetched and saved as a blob.
    const token = getAccessToken();
    const response = await fetch(buildApiUrl(`/api/v1/files/${fileId}/content`), {
      headers: { Authorization: `Bearer ${token ?? ''}` },
    });
    if (!response.ok) { setError('Download failed.'); return; }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
  };

  const all = files.data ?? [];
  const visible = filter.trim()
    ? all.filter((f) => f.filename.toLowerCase().includes(filter.trim().toLowerCase()))
    : all;
  const failed = all.filter((f) => f.status === 'failed').length;
  const pending = all.filter((f) => IN_PROGRESS.has(f.status)).length;

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? files.error} />

      <Card
        title="Documents"
        actions={
          <>
            <label className="visually-hidden" htmlFor={`${id}-upload`}>Upload documents to the knowledge base</label>
            <input id={`${id}-upload`} ref={input} type="file" multiple className="field-control" disabled={busy}
              onChange={(e) => void onUpload(e.target.files)} />
          </>
        }
      >
        <p className="panel-muted">
          Uploaded documents are extracted and indexed. Agents working in this project automatically receive the
          passages relevant to each request. {all.length} document{all.length === 1 ? '' : 's'}
          {pending ? ` · ${pending} processing` : ''}{failed ? ` · ${failed} failed` : ''}
        </p>
        {all.length > 0 ? (
          <input className="field-control" aria-label="Filter documents by name" placeholder="Filter by name"
            value={filter} onChange={(e) => setFilter(e.target.value)} />
        ) : null}
        {files.loading && !files.data ? <Loading /> : null}
        {files.data && all.length === 0 ? <Empty>No documents yet. Upload text, Markdown, CSV, JSON or PDF files.</Empty> : null}
        {files.data && all.length > 0 && visible.length === 0 ? <Empty>No document matches that name.</Empty> : null}
        {visible.length > 0 ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr><th>Name</th><th>Size</th><th>Status</th><th>Index</th><th>Uploaded</th><th><span className="visually-hidden">Actions</span></th></tr>
              </thead>
              <tbody>
                {visible.map((f) => (
                  <tr key={f.id}>
                    <td>
                      {f.filename}
                      <div className="panel-muted">{f.content_type}</div>
                      {f.error ? <div className="panel-muted" role="note">Error: {f.error}</div> : null}
                    </td>
                    <td>{formatBytes(f.size_bytes)}</td>
                    <td><Badge value={f.status} /></td>
                    <td>{indexSummary(f)}</td>
                    <td>{formatDate(f.created_at)}</td>
                    <td className="panel-row">
                      {f.has_text ? (
                        <button type="button" className="button-quiet panel-button-sm" onClick={() => void showText(f.id, f.filename)}>Preview</button>
                      ) : null}
                      <button type="button" className="button-quiet panel-button-sm" onClick={() => void download(f.id, f.filename)}>Download</button>
                      {f.status === 'failed' || (f.status === 'ready' && f.has_text) ? (
                        <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                          onClick={() => void act(() => reprocessFile(requestAuthenticated, f.id)).then(() => files.reload())}>
                          {f.status === 'failed' ? 'Retry' : 'Reindex'}
                        </button>
                      ) : null}
                      <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                        onClick={() => {
                          if (window.confirm(`Delete ${f.filename}? It is removed from the knowledge base.`)) {
                            void act(() => deleteFile(requestAuthenticated, f.id)).then(() => files.reload());
                          }
                        }}>
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>

      {preview ? (
        <Card title={`Extracted text — ${preview.name}`}
          actions={<button type="button" className="button-quiet panel-button-sm" onClick={() => setPreview(null)}>Close</button>}>
          <pre className="panel-pre">{preview.text}</pre>
          {preview.truncated ? <span className="panel-muted">Preview truncated.</span> : null}
        </Card>
      ) : null}

      <Card title="Search knowledge">
        <form className="panel-row" role="search" onSubmit={(e) => void onSearch(e)}>
          <label className="visually-hidden" htmlFor={`${id}-search`}>Search this project&apos;s documents</label>
          <input id={`${id}-search`} className="field-control" placeholder="Ask or search across documents" maxLength={500}
            value={query} onChange={(e) => setQuery(e.target.value)} />
          <button type="submit" className="button-primary panel-button-sm" disabled={searching || query.trim().length < 2}>
            {searching ? 'Searching…' : 'Search'}
          </button>
        </form>
        {hits && hits.results.length === 0 ? <Empty>Nothing in this project&apos;s documents matches “{hits.query}”.</Empty> : null}
        {hits && hits.results.length > 0 ? (
          <ul className="panel-list" aria-label="Search results">
            {hits.results.map((h) => (
              <li key={`${h.file_id}-${h.chunk_index}`} className="panel-card">
                <div className="panel-row">
                  <strong>{h.filename}</strong>
                  <span className="panel-muted">part {h.chunk_index + 1}</span>
                  <Badge value={h.match} />
                </div>
                <p className="panel-pre">{h.excerpt}</p>
              </li>
            ))}
          </ul>
        ) : null}
      </Card>
    </div>
  );
}
