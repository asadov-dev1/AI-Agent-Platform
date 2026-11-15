'use client';

import { Suspense, use, type ReactElement } from 'react';
import { default as nextDynamic } from 'next/dynamic';

import { ChatApp } from '@/components/chat/chat-app';

const WorkspaceProjectProvider = nextDynamic(
  () => import('@/components/providers/workspace-project-provider').then((mod) => mod.WorkspaceProjectProvider)
);

export default function ConversationPage({ params }: { params: Promise<{ conversationId: string }> }): ReactElement {
  const { conversationId } = use(params);
  const parsedId = Number(conversationId);

  return (
    <Suspense fallback={<div className="session-loading-shell" role="status" aria-live="polite"><div className="session-loading-indicator"><span className="session-loading-dot" aria-hidden="true" />Loading session…</div></div>}>
      <WorkspaceProjectProvider>
        <ChatApp initialConversationId={Number.isNaN(parsedId) ? null : parsedId} />
      </WorkspaceProjectProvider>
    </Suspense>
  );
}
