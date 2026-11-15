'use client';

import { createContext, useContext, useState, type ReactNode, type ReactElement } from 'react';

interface WorkspaceProjectContextValue {
  selectedWorkspaceId: number | null;
  selectedProjectId: number | null;
  setSelectedWorkspaceId: (id: number | null) => void;
  setSelectedProjectId: (id: number | null) => void;
}

const WorkspaceProjectContext = createContext<WorkspaceProjectContextValue | null>(null);

export function WorkspaceProjectProvider({ children }: { children: ReactNode }): ReactElement {
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<number | null>(null);
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(null);

  return (
    <WorkspaceProjectContext.Provider value={{
      selectedWorkspaceId,
      selectedProjectId,
      setSelectedWorkspaceId,
      setSelectedProjectId,
    }}>
      {children}
    </WorkspaceProjectContext.Provider>
  );
}

export function useWorkspaceProject(): WorkspaceProjectContextValue {
  const context = useContext(WorkspaceProjectContext);
  if (!context) {
    throw new Error('useWorkspaceProject must be used within a WorkspaceProjectProvider');
  }
  return context;
}