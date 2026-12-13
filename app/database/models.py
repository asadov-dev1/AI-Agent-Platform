"""Imports every ORM model so SQLAlchemy's mapper registry is fully
populated before any query runs -- regardless of which entrypoint
(FastAPI app, Celery worker, Alembic, a script) starts first.

Without this, a process that only touches one domain module (e.g. the
Celery worker touching only Message) can fail to resolve string-based
relationship() references to a model it never imported (e.g. "User").

Import this module, not the individual domain modules, from any
process-startup path (init_engine, celery_app, alembic env).
"""
from app.domain.users.models import User  # noqa: F401
from app.domain.users.refresh_token_model import RefreshToken  # noqa: F401
from app.domain.conversations.models import Conversation, Message  # noqa: F401
from app.domain.conversations.task_analysis_model import TaskAnalysis  # noqa: F401
from app.domain.conversations.execution_metric_model import ExecutionMetric  # noqa: F401
from app.domain.workspaces.models import (  # noqa: F401
    Workspace,
    WorkspaceMember,
    Project,
    ProjectMember,
)
from app.domain.sandbox.models import (  # noqa: F401
    Sandbox,
    SandboxEvent,
)
from app.domain.usages.models import UsageRecord  # noqa: F401
from app.domain.audit.models import AuditLog  # noqa: F401
from app.domain.quotas.models import UserQuota  # noqa: F401
from app.domain.providers.models import LlmProvider, UserModelPreference  # noqa: F401
from app.domain.notifications.models import Notification  # noqa: F401
from app.domain.jobs.models import BackgroundJob  # noqa: F401
from app.domain.files.models import MessageAttachment, ProjectFile  # noqa: F401
from app.domain.approvals.models import ToolApproval  # noqa: F401
from app.domain.memory.models import (  # noqa: F401
    Memory, MemoryConflict, MemorySettings, MemorySource, MemoryVersion,
)
from app.domain.knowledge.models import (  # noqa: F401
    KgEntity, KgEvidence, KgRelation, MemoryEntityLink,
)
from app.domain.agents.models import AgentInstall, CustomAgent  # noqa: F401
from app.domain.workflows.models import Workflow, WorkflowRun  # noqa: F401
from app.domain.browser.models import BrowserAction, BrowserSession  # noqa: F401
from app.domain.evaluations.models import EvaluationRun, EvaluationSuite  # noqa: F401
from app.domain.autonomy.models import AutonomousProject  # noqa: F401
from app.domain.research.models import ResearchClaim, ResearchSession, ResearchSource  # noqa: F401
from app.domain.code.models import (  # noqa: F401
    CodeChunk, CodeCommand, CodeEdge, CodeFile, CodeProject, CodeReview, CodeSymbol, CodeTask, GitConnection,
)
from app.domain.proactive.models import (  # noqa: F401
    GoalEvent, HeldNotification, Monitor, MonitorCheck, NotificationPreference, ProactiveGoal,
)
from app.domain.media.models import MediaAsset, MediaPreference  # noqa: F401
from app.domain.devices.models import Device, SyncTombstone  # noqa: F401
from app.domain.developer.models import ApiKey, WebhookDelivery, WebhookEndpoint  # noqa: F401
from app.domain.marketplace.models import (  # noqa: F401
    Install, IntegrationCredential, Listing, ModerationEvent, Publisher, Review, ReviewReport, UsageEvent, Version,
)
from app.domain.organizations.models import (  # noqa: F401
    Organization, OrganizationInvitation, OrganizationMember, OrganizationPolicyEntry,
    OrganizationQuota, OrganizationShare, OrganizationSsoConfig, SsoIdentity, UserMfa,
)
from app.domain.billing.models import (  # noqa: F401
    Adjustment, BillingAccount, BillingEvent, Checkout, Invoice, MarketplacePurchase, MarketplaceSubscription, Payment,
    Plan, PublisherRevenueEntry, Subscription, UsageMeterEvent,
)
from app.domain.ops.models import AuditSeal, OpsAlertEvent, OpsAlertRule  # noqa: F401
from app.domain.extension.models import ExtensionConnection, ExtensionPairing  # noqa: F401
from app.domain.tool_operations.models import ToolOperation, ToolOperationDecision  # noqa: F401
from app.domain.platform.models import (  # noqa: F401
    ContactMessage, ContentEntry, ContentRevision, PlatformSetting, SupportAccessGrant,
)
