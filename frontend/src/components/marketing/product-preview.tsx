import type { ReactElement } from 'react';

/** A labelled illustration of the workspace UI (not a live screenshot). */
export function ProductPreview(): ReactElement {
  return (
    <figure className="mk-preview" aria-label="Illustration of the workspace interface">
      <div className="mk-preview-bar"><span /><span /><span /><em>Workspace · illustration</em></div>
      <div className="mk-preview-body">
        <aside className="mk-preview-side">
          {['Chat', 'Goals', 'Research', 'Code', 'Workflows', 'Memory'].map((x, i) => <span key={x} className={i === 0 ? 'active' : ''}>{x}</span>)}
        </aside>
        <div className="mk-preview-main">
          <div className="mk-bubble mk-bubble-user">Compare edge AI chip vendors and flag weak evidence.</div>
          <div className="mk-steps-mini">
            <span className="ok">Task analysis</span><span className="ok">Research agent</span><span className="ok">18 sources</span><span className="warn">2 single-source claims</span>
          </div>
          <div className="mk-bubble">Three vendors lead on performance-per-watt. Two benchmark claims could only be traced to one source and are marked unverified.</div>
          <div className="mk-approval">Approval needed · <strong>web_fetch</strong> on 3 new domains <span>Approve</span></div>
        </div>
      </div>
      <figcaption className="mk-small mk-muted">Illustration. Try the interactive demo for the explorable version.</figcaption>
    </figure>
  );
}
