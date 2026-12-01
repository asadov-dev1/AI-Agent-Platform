'use client';

import type { ReactElement } from 'react';

import { ProjectKnowledge } from '@/components/platform/project-knowledge';
import { useWorkspaceProject } from '@/components/providers/workspace-project-provider';
import { Empty, PanelPage } from '@/components/ui/panel';

export function FilesPanel(): ReactElement {
  const { selectedProjectId } = useWorkspaceProject();
  if (!selectedProjectId) {
    return (
      <PanelPage title="Files" description="Files belong to a project.">
        <Empty>Select or create a project in the sidebar first.</Empty>
      </PanelPage>
    );
  }
  return (
    <PanelPage
      title="Files"
      description="The active project's knowledge base: upload, search and manage documents that agents use in this project."
    >
      <ProjectKnowledge projectId={selectedProjectId} />
    </PanelPage>
  );
}
