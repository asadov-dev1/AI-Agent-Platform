import { Suspense } from 'react';
import type { ReactElement } from 'react';
import { default as nextDynamic } from 'next/dynamic';

const MetricsPanel = nextDynamic(
  () => import('@/components/metrics/metrics-panel').then((mod) => mod.MetricsPanel),
  { loading: () => <div className="session-loading-shell" role="status" aria-live="polite"><div className="session-loading-indicator"><span className="session-loading-dot" aria-hidden="true" />Loading session…</div></div> }
);

const AppShell = nextDynamic(
  () => import('@/components/layout/app-shell').then((mod) => mod.AppShell)
);

const WorkspaceProjectProvider = nextDynamic(
  () => import('@/components/providers/workspace-project-provider').then((mod) => mod.WorkspaceProjectProvider)
);

export const dynamic = 'force-dynamic';

export default function MetricsPage(): ReactElement {
  return (
    <Suspense fallback={<div className="session-loading-shell" role="status" aria-live="polite"><div className="session-loading-indicator"><span className="session-loading-dot" aria-hidden="true" />Loading session…</div></div>}>
      <WorkspaceProjectProvider>
        <AppShell>
          <MetricsPanel />
        </AppShell>
      </WorkspaceProjectProvider>
    </Suspense>
  );
}
