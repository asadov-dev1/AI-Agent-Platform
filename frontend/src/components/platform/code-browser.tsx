'use client';

import { useCallback, useState, type FormEvent, type ReactElement } from 'react';

import { Badge, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { sortTree } from '@/lib/code';
import { useLoader } from '@/lib/use-loader';
import type { Dependencies, FileContent, SearchHit, SymbolInfo, Trace, TreeEntry } from '@/types/code';

interface BrowserProps {
  loadDir: (path: string) => Promise<TreeEntry[]>;
  loadFile: (path: string) => Promise<FileContent>;
  /** Present only for a task worktree: the editor becomes writable. */
  saveFile?: (path: string, content: string) => Promise<unknown>;
  deleteFile?: (path: string) => Promise<unknown>;
  /** Changing this reloads the open tree and file (after an agent edit or rollback). */
  refreshKey?: number;
  readOnlyReason?: string;
  openPath?: string | null;
  onChanged?: () => void;
}

function TreeLevel({ path, depth, dirs, expanded, selected, onToggle, onOpen }: {
  path: string; depth: number; dirs: Record<string, TreeEntry[] | 'loading'>; expanded: Set<string>;
  selected: string | null; onToggle: (path: string) => void; onOpen: (path: string) => void;
}): ReactElement | null {
  const entries = dirs[path];
  if (!entries) return null;
  if (entries === 'loading') return <li className="panel-muted" style={{ paddingLeft: `${depth}rem` }}>Loading…</li>;
  return (
    <>
      {sortTree(entries).map((entry) => (
        <li key={entry.path} role="none">
          {entry.type === 'dir' ? (
            <>
              <button type="button" role="treeitem" aria-selected={false} aria-expanded={expanded.has(entry.path)} className="code-tree-item" style={{ paddingLeft: `${depth * 0.9 + 0.4}rem` }} onClick={() => onToggle(entry.path)}>
                {expanded.has(entry.path) ? '▾' : '▸'} {entry.name}/
              </button>
              {expanded.has(entry.path) ? (
                <ul role="group" className="code-tree-list">
                  <TreeLevel path={entry.path} depth={depth + 1} dirs={dirs} expanded={expanded} selected={selected} onToggle={onToggle} onOpen={onOpen} />
                </ul>
              ) : null}
            </>
          ) : (
            <button type="button" role="treeitem" aria-selected={selected === entry.path} className={`code-tree-item${selected === entry.path ? ' is-selected' : ''}`} style={{ paddingLeft: `${depth * 0.9 + 0.4}rem` }} onClick={() => onOpen(entry.path)}>
              {entry.name}
            </button>
          )}
        </li>
      ))}
    </>
  );
}

export function FileBrowser({ loadDir, loadFile, saveFile, deleteFile, refreshKey = 0, readOnlyReason, openPath, onChanged }: BrowserProps): ReactElement {
  // Remounting on refresh resets the (cached) subdirectory listings, so a tree
  // never shows entries from before an agent edit or rollback.
  return <BrowserBody key={refreshKey} {...{ loadDir, loadFile, saveFile, deleteFile, refreshKey, readOnlyReason, openPath, onChanged }} />;
}

function BrowserBody({ loadDir, loadFile, saveFile, deleteFile, readOnlyReason, openPath, onChanged }: BrowserProps): ReactElement {
  const [dirs, setDirs] = useState<Record<string, TreeEntry[] | 'loading'>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [picked, setPicked] = useState<string | null>(null);
  const [edit, setEdit] = useState<{ path: string; base: string; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const root = useLoader(() => loadDir(''), [loadDir]);
  const target = picked ?? openPath ?? null;
  const loaded = useLoader<FileContent | null>(async () => (target ? loadFile(target) : null), [target, loadFile]);
  const file = loaded.data;

  const readDir = useCallback(async (path: string) => {
    try {
      const entries = await loadDir(path);
      setDirs((prev) => ({ ...prev, [path]: entries }));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not load the directory.');
      setDirs((prev) => { const next = { ...prev }; delete next[path]; return next; });
    }
  }, [loadDir]);

  const allDirs: Record<string, TreeEntry[] | 'loading'> = { ...dirs, ...(root.data ? { '': root.data } : {}) };

  const toggle = (path: string) => {
    const opening = !expanded.has(path);
    setExpanded((prev) => {
      const next = new Set(prev);
      if (opening) next.add(path); else next.delete(path);
      return next;
    });
    if (opening && !dirs[path]) {
      setDirs((prev) => ({ ...prev, [path]: 'loading' }));
      void readDir(path);
    }
  };

  const value = file && edit && edit.path === file.path && edit.base === file.content ? edit.text : file?.content ?? '';
  const dirty = file !== null && value !== file.content;
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!file || !saveFile) return;
    setBusy(true); setError(null);
    try {
      await saveFile(file.path, value);
      setNotice('Saved to the task worktree.');
      await loaded.reload();
      onChanged?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Could not save the file.');
    } finally { setBusy(false); }
  };

  return (
    <div className="code-browser">
      <nav aria-label="Repository files" className="code-tree">
        <ul role="tree" className="code-tree-list">
          <TreeLevel path="" depth={0} dirs={allDirs} expanded={expanded} selected={file?.path ?? null} onToggle={toggle} onOpen={(p) => { setPicked(p); setNotice(null); setError(null); }} />
        </ul>
        {root.loading && !root.data ? <Loading /> : null}
        <ErrorNote message={root.error} />
      </nav>
      <section className="code-editor" aria-label="File editor">
        <ErrorNote message={error ?? loaded.error} />
        {readOnlyReason ? <div className="panel-muted">{readOnlyReason}</div> : null}
        {file ? (
          <form className="panel-stack" onSubmit={(e) => void save(e)}>
            <div className="panel-row">
              <strong>{file.path}</strong>
              {file.language ? <Badge value={file.language} /> : null}
              <span className="panel-muted">{file.size} bytes</span>
              {dirty ? <span className="panel-muted" role="status">unsaved changes</span> : null}
            </div>
            <label className="field-label" htmlFor="code-editor-text">{saveFile ? `Edit ${file.path}` : `Contents of ${file.path}`}</label>
            <textarea id="code-editor-text" className="field-control code-textarea" spellCheck={false} readOnly={!saveFile} value={value} onChange={(e) => setEdit({ path: file.path, base: file.content, text: e.target.value })} />
            {saveFile ? (
              <div className="panel-row">
                <button type="submit" className="button-primary panel-button-sm" disabled={busy || !dirty}>Save</button>
                {deleteFile ? (
                  <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => {
                    if (!window.confirm(`Delete ${file.path} from this task?`)) return;
                    setBusy(true);
                    void deleteFile(file.path).then(() => { setPicked(null); onChanged?.(); }).catch((c: unknown) => setError(c instanceof Error ? c.message : 'Could not delete.')).finally(() => setBusy(false));
                  }}>Delete file</button>
                ) : null}
                {notice ? <span className="panel-muted" role="status">{notice}</span> : null}
              </div>
            ) : null}
          </form>
        ) : loaded.loading && target ? <Loading /> : <Empty>Select a file to view it.</Empty>}
      </section>
    </div>
  );
}

interface IntelProps {
  search: (q: string) => Promise<SearchHit[]>;
  symbols: (name: string) => Promise<SymbolInfo[]>;
  trace: (name: string) => Promise<Trace>;
  dependencies: (path: string) => Promise<Dependencies>;
  onOpen: (path: string) => void;
}

/** Semantic/text search, symbol lookup, call tracing and file dependencies over the code index. */
export function CodeIntel({ search, symbols, trace, dependencies, onOpen }: IntelProps): ReactElement {
  const [q, setQ] = useState('');
  const [mode, setMode] = useState<'search' | 'symbol' | 'deps'>('search');
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [defs, setDefs] = useState<SymbolInfo[] | null>(null);
  const [tr, setTr] = useState<Trace | null>(null);
  const [deps, setDeps] = useState<Dependencies | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true); setError(null);
    try {
      if (mode === 'search') setHits(await search(q.trim()));
      else if (mode === 'symbol') { const name = q.trim(); const [d, t] = await Promise.all([symbols(name), trace(name)]); setDefs(d); setTr(t); }
      else setDeps(await dependencies(q.trim()));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The lookup failed.');
    } finally { setBusy(false); }
  };

  const link = (path: string, line?: number) => (
    <button type="button" className="button-quiet panel-button-sm" onClick={() => onOpen(path)}>{path}{line ? `:${line}` : ''}</button>
  );

  return (
    <div className="panel-stack">
      <form className="panel-row" role="search" onSubmit={(e) => void run(e)}>
        <label className="field-label" htmlFor="intel-mode">Lookup</label>
        <select id="intel-mode" className="field-control" value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
          <option value="search">Search code (semantic + text)</option>
          <option value="symbol">Find a function/class and trace callers</option>
          <option value="deps">File dependencies</option>
        </select>
        <label className="field-label" htmlFor="intel-q">{mode === 'deps' ? 'File path' : mode === 'symbol' ? 'Symbol name' : 'Query'}</label>
        <input id="intel-q" className="field-control" required minLength={mode === 'search' ? 2 : 1} maxLength={300} value={q} onChange={(e) => setQ(e.target.value)} />
        <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !q.trim()}>Look up</button>
      </form>
      <ErrorNote message={error} />
      {mode === 'search' && hits ? (
        hits.length === 0 ? <Empty>No matches in the index.</Empty> : (
          <ul className="panel-stack" aria-label="Search results">
            {hits.map((h) => (
              <li key={`${h.path}:${h.start_line}`}>
                <div className="panel-row">{link(h.path, h.start_line)}<Badge value={h.match} />{h.score !== null ? <span className="panel-muted">{h.score}</span> : null}</div>
                <pre className="code-snippet">{h.snippet}</pre>
              </li>
            ))}
          </ul>
        )
      ) : null}
      {mode === 'symbol' && defs && tr ? (
        <div className="panel-stack">
          <strong>Definitions</strong>
          {defs.length === 0 ? <Empty>No symbol with that name.</Empty> : (
            <ul className="panel-stack" aria-label="Definitions">
              {defs.map((s) => <li key={`${s.path}:${s.line}`} className="panel-row">{link(s.path, s.line)}<code>{s.signature}</code></li>)}
            </ul>
          )}
          <strong>Called from ({tr.callers.length})</strong>
          {tr.approximate ? <span className="panel-muted">Call sites are matched by name, so common names may include unrelated functions.</span> : null}
          <ul className="panel-stack" aria-label="Callers">
            {tr.callers.map((c) => <li key={`${c.path}:${c.line}`} className="panel-row">{link(c.path, c.line)}<span className="panel-muted">in {c.container || 'module level'}</span></li>)}
          </ul>
          {tr.callees.length > 0 ? <div><strong>Calls:</strong> <span className="panel-muted">{tr.callees.join(', ')}</span></div> : null}
        </div>
      ) : null}
      {mode === 'deps' && deps ? (
        <div className="panel-stack">
          <strong>Imports</strong>
          <ul className="panel-stack" aria-label="Imports">
            {deps.imports.map((i) => <li key={`${i.module}:${i.line}`} className="panel-row"><code>{i.module}</code>{i.path ? link(i.path) : <span className="panel-muted">external</span>}</li>)}
          </ul>
          <strong>Imported by</strong>
          <ul className="panel-stack" aria-label="Imported by">
            {deps.imported_by.length === 0 ? <li className="panel-muted">Nothing in the repository imports this file.</li> : deps.imported_by.map((p) => <li key={p}>{link(p)}</li>)}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
