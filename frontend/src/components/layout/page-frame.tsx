'use client';

import { Suspense, type ReactElement, type ReactNode } from 'react';

import { AppShell } from '@/components/layout/app-shell';
import { WorkspaceProjectProvider } from '@/components/providers/workspace-project-provider';

/** The standard authenticated page: providers + app shell + a loading fallback. */
export function PageFrame({ children }: { children: ReactNode }): ReactElement {
  return (
    <Suspense
      fallback={
        <div className="session-loading-shell" role="status" aria-live="polite">
          <div className="session-loading-indicator">
            <span className="session-loading-dot" aria-hidden="true" />
            Loading…
          </div>
        </div>
      }
    >
      <WorkspaceProjectProvider>
        <AppShell>{children}</AppShell>
      </WorkspaceProjectProvider>
    </Suspense>
  );
}
