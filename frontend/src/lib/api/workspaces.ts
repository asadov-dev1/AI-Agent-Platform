import type { WorkspaceItem, WorkspaceMemberItem, ProjectItem, ProjectMemberItem } from '@/types/api';

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;


export async function listWorkspaces(request: AuthenticatedRequest, params?: { beforeId?: number | null; limit?: number }): Promise<WorkspaceItem[]> {
  const searchParams = new URLSearchParams();

  if (params?.beforeId !== undefined && params.beforeId !== null) {
    searchParams.set('before_id', String(params.beforeId));
  }

  if (params?.limit !== undefined) {
    searchParams.set('limit', String(params.limit));
  }

  const query = searchParams.toString();
  const path = query ? `/api/v1/workspaces?${query}` : '/api/v1/workspaces';

  return request<WorkspaceItem[]>(path, {
    method: 'GET',
  });
}

export async function createWorkspace(request: AuthenticatedRequest, payload: { name: string; description?: string | null }): Promise<WorkspaceItem> {
  return request('/api/v1/workspaces', {
    method: 'POST',
    json: payload,
  });
}

export async function getWorkspace(request: AuthenticatedRequest, workspaceId: number): Promise<WorkspaceItem> {
  return request(`/api/v1/workspaces/${workspaceId}`, {
    method: 'GET',
  });
}

export async function updateWorkspace(request: AuthenticatedRequest, workspaceId: number, payload: { name?: string; description?: string | null }): Promise<WorkspaceItem> {
  return request(`/api/v1/workspaces/${workspaceId}`, {
    method: 'PATCH',
    json: payload,
  });
}

export async function deleteWorkspace(request: AuthenticatedRequest, workspaceId: number): Promise<void> {
  return request(`/api/v1/workspaces/${workspaceId}`, {
    method: 'DELETE',
  });
}

export async function listWorkspaceMembers(request: AuthenticatedRequest, workspaceId: number): Promise<WorkspaceMemberItem[]> {
  return request(`/api/v1/workspaces/${workspaceId}/members`, {
    method: 'GET',
  });
}

export async function addWorkspaceMember(request: AuthenticatedRequest, workspaceId: number, payload: { user_id: number; role?: 'owner' | 'admin' | 'member' }): Promise<WorkspaceMemberItem> {
  return request(`/api/v1/workspaces/${workspaceId}/members`, {
    method: 'POST',
    json: payload,
  });
}

export async function removeWorkspaceMember(request: AuthenticatedRequest, workspaceId: number, userId: number): Promise<void> {
  return request(`/api/v1/workspaces/${workspaceId}/members/${userId}`, {
    method: 'DELETE',
  });
}


export async function listProjects(request: AuthenticatedRequest, params?: { workspaceId?: number | null; beforeId?: number | null; limit?: number }): Promise<ProjectItem[]> {
  const searchParams = new URLSearchParams();

  if (params?.workspaceId !== undefined && params.workspaceId !== null) {
    searchParams.set('workspace_id', String(params.workspaceId));
  }

  if (params?.beforeId !== undefined && params.beforeId !== null) {
    searchParams.set('before_id', String(params.beforeId));
  }

  if (params?.limit !== undefined) {
    searchParams.set('limit', String(params.limit));
  }

  const query = searchParams.toString();
  const path = query ? `/api/v1/projects?${query}` : '/api/v1/projects';

  return request<ProjectItem[]>(path, {
    method: 'GET',
  });
}

export async function createProject(request: AuthenticatedRequest, payload: { name: string; description?: string | null }, workspaceId: number): Promise<ProjectItem> {
  return request(`/api/v1/projects?workspace_id=${workspaceId}`, {
    method: 'POST',
    json: payload,
  });
}

export async function getProject(request: AuthenticatedRequest, projectId: number): Promise<ProjectItem> {
  return request(`/api/v1/projects/${projectId}`, {
    method: 'GET',
  });
}

export async function updateProject(request: AuthenticatedRequest, projectId: number, payload: { name?: string; description?: string | null; instructions?: string | null; default_agent_id?: string | null; default_model?: string | null }): Promise<ProjectItem> {
  return request(`/api/v1/projects/${projectId}`, {
    method: 'PATCH',
    json: payload,
  });
}

export async function deleteProject(request: AuthenticatedRequest, projectId: number): Promise<void> {
  return request(`/api/v1/projects/${projectId}`, {
    method: 'DELETE',
  });
}

export async function listProjectMembers(request: AuthenticatedRequest, projectId: number): Promise<ProjectMemberItem[]> {
  return request(`/api/v1/projects/${projectId}/members`, {
    method: 'GET',
  });
}

export async function addProjectMember(request: AuthenticatedRequest, projectId: number, payload: { user_id: number; role?: 'owner' | 'admin' | 'member' | 'viewer' }): Promise<ProjectMemberItem> {
  return request(`/api/v1/projects/${projectId}/members`, {
    method: 'POST',
    json: payload,
  });
}

export async function removeProjectMember(request: AuthenticatedRequest, projectId: number, userId: number): Promise<void> {
  return request(`/api/v1/projects/${projectId}/members/${userId}`, {
    method: 'DELETE',
  });
}