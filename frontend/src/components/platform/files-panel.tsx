'use client';

import { useRef, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { buildApiUrl } from '@/lib/api/client';
import { deleteFile, getFileText, listFiles, uploadFile } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import { Badge, Card, Empty, ErrorNote, formatBytes, formatDate, Loading, PanelPage } from '@/components/ui/panel';

export function FilesPanel(): ReactElement {
  const { requestAuthenticated, getAccessToken } = useAuth();
  const { selectedProjectId } = useWorkspaceProject();
  const [error, setError] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ name: string; text: string; truncated: boolean } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const { busy, act } = useAction(setError);
  // Files are processed in the background: poll while any is still in progress.
  const files = useLoader(
    (r) => (selectedProjectId ? listFiles(r, selectedProjectId) : Promise.resolve([])),
    [selectedProjectId],
    3000,
  );

  if (!selectedProjectId) {
    return (
      <PanelPage title="Files" description="Files belong to a project.">
        <Empty>Select or create a project in the sidebar first.</Empty>
      </PanelPage>
    );
  }

  const onUpload = async (file: File | undefined) => {
    if (!file) return;
    setError(null);
    if (await act(() => uploadFile(requestAuthenticated, selectedProjectId, file))) await files.reload();
    if (input.current) input.current.value = '';
  };

  const download = async (id: number, name: string) => {
    // The download needs the bearer token, so it is fetched and saved as a blob.
    const token = getAccessToken();
    const response = await fetch(buildApiUrl(`/api/v1/files/${id}/content`), { headers: { Authorization: `Bearer ${token ?? ''}` } });
    if (!response.ok) { setError('Download failed.'); return; }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    URL.revokeObjectURL(url);
  };

  const showText = async (id: number, name: string) => {
    setError(null);
    try {
      const result = await getFileText(requestAuthenticated, id);
      setPreview({ name, text: result.text, truncated: result.truncated });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not load the text.');
    }
  };

  return (
    <PanelPage
      title="Files"
      description="Upload documents to this project. Their text is extracted and can be attached to a chat message or searched by agents."
      actions={
        <>
          <label className="visually-hidden" htmlFor="file-input">Choose a file to upload</label>
          <input id="file-input" ref={input} type="file" className="field-control" disabled={busy} onChange={(e) => void onUpload(e.target.files?.[0])} />
        </>
      }
    >
      <ErrorNote message={error ?? files.error} />
      <Card>
        {files.loading && !files.data ? <Loading /> : null}
        {files.data && files.data.length === 0 ? <Empty>No files in this project yet.</Empty> : null}
        {files.data && files.data.length > 0 ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead><tr><th>Name</th><th>Type</th><th>Size</th><th>Status</th><th>Uploaded</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
              <tbody>
                {files.data.map((f) => (
                  <tr key={f.id}>
                    <td>{f.filename}{f.error ? <div className="panel-muted">{f.error}</div> : null}</td>
                    <td>{f.content_type}</td>
                    <td>{formatBytes(f.size_bytes)}</td>
                    <td><Badge value={f.status} /></td>
                    <td>{formatDate(f.created_at)}</td>
                    <td className="panel-row">
                      {f.has_text ? <button type="button" className="button-quiet panel-button-sm" onClick={() => void showText(f.id, f.filename)}>Text</button> : null}
                      <button type="button" className="button-quiet panel-button-sm" onClick={() => void download(f.id, f.filename)}>Download</button>
                      <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => { if (window.confirm(`Delete ${f.filename}?`)) void act(() => deleteFile(requestAuthenticated, f.id)).then(() => files.reload()); }}>Delete</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>
      {preview ? (
        <Card title={`Extracted text — ${preview.name}`} actions={<button type="button" className="button-quiet panel-button-sm" onClick={() => setPreview(null)}>Close</button>}>
          <pre className="panel-pre">{preview.text}</pre>
          {preview.truncated ? <span className="panel-muted">Preview truncated.</span> : null}
        </Card>
      ) : null}
    </PanelPage>
  );
}
