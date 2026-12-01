from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.org_scope import org_visible
from app.domain.workspaces.models import (
    Project,
    ProjectMember,
    ProjectRole,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)


class WorkspaceRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        owner_id: int,
        name: str,
        description: str | None = None,
    ) -> Workspace:
        workspace = Workspace(
            owner_id=owner_id,
            name=name,
            description=description,
        )
        self._session.add(workspace)
        await self._session.flush()

        # Add owner as workspace member with 'owner' role
        owner_member = WorkspaceMember(
            workspace_id=workspace.id,
            user_id=owner_id,
            role=WorkspaceRole.owner.value,
        )
        self._session.add(owner_member)
        await self._session.flush()

        return workspace

    async def get_by_id(self, workspace_id: int) -> Workspace | None:
        return await self._session.get(Workspace, workspace_id)

    async def get_owned(self, workspace_id: int, user_id: int) -> Workspace | None:
        """Load a workspace ONLY if it belongs to user_id (owner)."""
        from sqlalchemy import select

        result = await self._session.execute(
            select(Workspace).where(
                Workspace.id == workspace_id,
                Workspace.owner_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def get_accessible(self, workspace_id: int, user_id: int) -> Workspace | None:
        """Load a workspace if the user is a member (any role)."""
        from sqlalchemy import select

        result = await self._session.execute(
            select(Workspace)
            .join(WorkspaceMember, Workspace.id == WorkspaceMember.workspace_id)
            .where(
                Workspace.id == workspace_id,
                WorkspaceMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def list_page_for_user(
        self, user_id: int, before_id: int | None, limit: int
    ) -> list[Workspace]:
        """List workspaces where user is a member, newest first."""
        from sqlalchemy import select

        statement = (
            select(Workspace)
            .join(WorkspaceMember, Workspace.id == WorkspaceMember.workspace_id)
            .where(
                WorkspaceMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        if before_id is not None:
            statement = statement.where(Workspace.id < before_id)
        result = await self._session.execute(
            statement.order_by(Workspace.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def update(
        self,
        workspace_id: int,
        name: str | None = None,
        description: str | None = None,
    ) -> Workspace | None:
        workspace = await self.get_by_id(workspace_id)
        if workspace is None:
            return None

        if name is not None:
            workspace.name = name
        if description is not None:
            workspace.description = description

        await self._session.flush()
        return workspace

    async def delete(self, workspace_id: int) -> bool:
        workspace = await self.get_by_id(workspace_id)
        if workspace is None:
            return False
        await self._session.delete(workspace)
        await self._session.flush()
        return True


class WorkspaceMemberRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(
        self,
        workspace_id: int,
        user_id: int,
        role: str = WorkspaceRole.member.value,
    ) -> WorkspaceMember:
        member = WorkspaceMember(
            workspace_id=workspace_id,
            user_id=user_id,
            role=role,
        )
        self._session.add(member)
        await self._session.flush()
        return member

    async def get(self, workspace_id: int, user_id: int) -> WorkspaceMember | None:
        result = await self._session.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def remove(self, workspace_id: int, user_id: int) -> bool:
        member = await self.get(workspace_id, user_id)
        if member is None:
            return False
        await self._session.delete(member)
        await self._session.flush()
        return True

    async def list_for_workspace(self, workspace_id: int) -> list[WorkspaceMember]:
        result = await self._session.execute(
            select(WorkspaceMember).where(
                WorkspaceMember.workspace_id == workspace_id
            )
        )
        return list(result.scalars().all())

    async def list_for_user(self, user_id: int) -> list[WorkspaceMember]:
        result = await self._session.execute(
            select(WorkspaceMember).where(WorkspaceMember.user_id == user_id)
        )
        return list(result.scalars().all())


class ProjectRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        workspace_id: int,
        owner_id: int,
        name: str,
        description: str | None = None,
    ) -> Project:
        project = Project(
            workspace_id=workspace_id,
            owner_id=owner_id,
            name=name,
            description=description,
        )
        self._session.add(project)
        await self._session.flush()

        # Add owner as project member with 'owner' role
        owner_member = ProjectMember(
            project_id=project.id,
            user_id=owner_id,
            role=ProjectRole.owner.value,
        )
        self._session.add(owner_member)
        await self._session.flush()

        return project

    async def get_by_id(self, project_id: int) -> Project | None:
        return await self._session.get(Project, project_id)

    async def get_owned(self, project_id: int, user_id: int) -> Project | None:
        """Load a project ONLY if it belongs to user_id (owner)."""
        from sqlalchemy import select

        result = await self._session.execute(
            select(Project)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                Project.id == project_id,
                Project.owner_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def get_accessible(self, project_id: int, user_id: int) -> Project | None:
        """Load a project if the user is a member (any role)."""
        from sqlalchemy import select

        result = await self._session.execute(
            select(Project)
            .join(ProjectMember, Project.id == ProjectMember.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                Project.id == project_id,
                ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def list_for_workspace(
        self, workspace_id: int, user_id: int, before_id: int | None, limit: int
    ) -> list[Project]:
        """List projects in a workspace where user is a member, newest first."""
        from sqlalchemy import select

        statement = (
            select(Project)
            .join(ProjectMember, Project.id == ProjectMember.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                Project.workspace_id == workspace_id,
                ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        if before_id is not None:
            statement = statement.where(Project.id < before_id)
        result = await self._session.execute(
            statement.order_by(Project.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_page_for_user(
        self, user_id: int, before_id: int | None, limit: int
    ) -> list[Project]:
        """List all projects where user is a member, newest first."""
        from sqlalchemy import select

        statement = (
            select(Project)
            .join(ProjectMember, Project.id == ProjectMember.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        if before_id is not None:
            statement = statement.where(Project.id < before_id)
        result = await self._session.execute(
            statement.order_by(Project.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def update(
        self,
        project_id: int,
        name: str | None = None,
        description: str | None = None,
        config: dict[str, str | None] | None = None,
    ) -> Project | None:
        project = await self.get_by_id(project_id)
        if project is None:
            return None

        if name is not None:
            project.name = name
        if description is not None:
            project.description = description
        # Context/agent fields: only keys present are written (None clears).
        for key, value in (config or {}).items():
            if key in ("instructions", "default_agent_id", "default_model"):
                setattr(project, key, value)

        await self._session.flush()
        # updated_at is set by the database on UPDATE (onupdate=func.now())
        # and expired by the flush: load it now, not lazily in a sync context.
        await self._session.refresh(project)
        return project

    async def delete(self, project_id: int) -> bool:
        project = await self.get_by_id(project_id)
        if project is None:
            return False
        await self._session.delete(project)
        await self._session.flush()
        return True


class ProjectMemberRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(
        self,
        project_id: int,
        user_id: int,
        role: str = ProjectRole.member.value,
    ) -> ProjectMember:
        member = ProjectMember(
            project_id=project_id,
            user_id=user_id,
            role=role,
        )
        self._session.add(member)
        await self._session.flush()
        return member

    async def get(self, project_id: int, user_id: int) -> ProjectMember | None:
        """The caller's membership, only while the project's organization
        (if any) still admits them -- a stale row never grants access."""
        result = await self._session.execute(
            select(ProjectMember)
            .join(Project, Project.id == ProjectMember.project_id)
            .join(Workspace, Workspace.id == Project.workspace_id)
            .where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
                org_visible(Workspace.organization_id, user_id),
            )
        )
        return result.scalar_one_or_none()

    async def remove(self, project_id: int, user_id: int) -> bool:
        result = await self._session.execute(
            delete(ProjectMember).where(
                ProjectMember.project_id == project_id, ProjectMember.user_id == user_id
            )
        )
        await self._session.flush()
        return result.rowcount > 0

    async def list_for_project(self, project_id: int) -> list[ProjectMember]:
        result = await self._session.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id
            )
        )
        return list(result.scalars().all())

    async def list_for_user(self, user_id: int) -> list[ProjectMember]:
        result = await self._session.execute(
            select(ProjectMember).where(ProjectMember.user_id == user_id)
        )
        return list(result.scalars().all())