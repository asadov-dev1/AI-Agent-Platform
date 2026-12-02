from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Kind = Literal["agent", "tool", "workflow_template", "integration"]
Visibility = Literal["public", "unlisted", "private"]


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PublisherCreate(_Req):
    slug: str = Field(min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
    display_name: str = Field(min_length=2, max_length=80)
    website: str | None = Field(default=None, max_length=255, pattern=r"^https://\S+$")
    bio: str | None = Field(default=None, max_length=500)


class PublisherUpdate(_Req):
    display_name: str | None = Field(default=None, min_length=2, max_length=80)
    website: str | None = Field(default=None, max_length=255, pattern=r"^https://\S+$")
    bio: str | None = Field(default=None, max_length=500)


class PublisherResponse(BaseModel):
    id: int
    slug: str
    display_name: str
    website: str | None
    bio: str | None = None
    verified: bool
    suspended: bool
    created_at: datetime


class PublisherBrief(BaseModel):
    slug: str
    display_name: str
    verified: bool


class ListingCreate(_Req):
    kind: Kind
    slug: str = Field(min_length=3, max_length=64)
    name: str = Field(min_length=2, max_length=80)
    summary: str = Field(min_length=5, max_length=200)
    description: str = Field(default="", max_length=8000)
    category: str = Field(min_length=2, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]*$")
    tags: list[str] = Field(default_factory=list, max_length=10)
    # paid = one-time purchase; subscription = recurring (billing_interval, optional trial_days)
    pricing_model: Literal["free", "paid", "subscription"] = "free"
    price_cents: int = Field(default=0, ge=0, le=1_000_000)
    currency: str = Field(default="USD", pattern="^[A-Z]{3}$")
    billing_interval: Literal["month", "year"] | None = None
    trial_days: int = Field(default=0, ge=0, le=90)
    visibility: Visibility = "public"


class ListingUpdate(_Req):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    summary: str | None = Field(default=None, min_length=5, max_length=200)
    description: str | None = Field(default=None, max_length=8000)
    category: str | None = Field(default=None, min_length=2, max_length=40, pattern=r"^[a-z0-9][a-z0-9-]*$")
    tags: list[str] | None = Field(default=None, max_length=10)
    pricing_model: Literal["free", "paid", "subscription"] | None = None
    price_cents: int | None = Field(default=None, ge=0, le=1_000_000)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    billing_interval: Literal["month", "year"] | None = None
    trial_days: int | None = Field(default=None, ge=0, le=90)
    visibility: Visibility | None = None


class VersionCreate(_Req):
    version: str = Field(min_length=5, max_length=32)
    changelog: str = Field(default="", max_length=2000)
    min_platform_version: str = Field(default="1.0.0", max_length=32)
    capabilities: list[str] = Field(default_factory=list, max_length=64)
    content: dict


class VersionUpdate(_Req):
    changelog: str | None = Field(default=None, max_length=2000)
    min_platform_version: str | None = Field(default=None, max_length=32)
    capabilities: list[str] | None = Field(default=None, max_length=64)
    content: dict | None = None


class VersionResponse(BaseModel):
    id: int
    listing_id: int
    version: str
    status: str
    changelog: str
    capabilities: list[str]
    risk_level: str
    min_platform_version: str
    review_note: str | None
    submitted_at: datetime | None
    created_at: datetime


class VersionDetail(VersionResponse):
    content: dict
    content_hash: str | None


class RollbackRequest(_Req):
    version_id: int = Field(ge=1, le=2_147_483_647)


class ListingResponse(BaseModel):
    """A listing as seen by users browsing (published version only)."""

    id: int
    slug: str
    kind: str
    name: str
    summary: str
    description: str
    category: str
    tags: list[str]
    pricing_model: str
    price_cents: int
    currency: str
    billing_interval: str | None = None
    trial_days: int = 0
    publisher: PublisherBrief
    version: str | None
    capabilities: list[str]
    risk_level: str | None
    compatible: bool
    install_count: int
    rating_average: float | None
    rating_count: int
    installed: bool = False
    visibility: str = "public"
    # Whether the caller may install/run it now (free, own listing, purchased or subscribed).
    entitled: bool = True


class ListingDetail(ListingResponse):
    content: dict | None = None
    changelog: str = ""
    versions: list[str] = Field(default_factory=list)
    run_count_30d: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PublisherProfile(BaseModel):
    slug: str
    display_name: str
    website: str | None
    bio: str | None
    verified: bool
    created_at: datetime
    listing_count: int
    total_installs: int
    rating_average: float | None
    rating_count: int
    listings: list[ListingResponse]


class OwnListingResponse(BaseModel):
    """A listing as its publisher sees it."""

    id: int
    slug: str
    kind: str
    name: str
    summary: str
    description: str
    category: str
    tags: list[str]
    pricing_model: str
    price_cents: int
    currency: str
    billing_interval: str | None = None
    trial_days: int = 0
    status: str
    visibility: str = "public"
    published_version_id: int | None
    install_count: int
    rating_average: float | None
    rating_count: int
    created_at: datetime
    updated_at: datetime


class CategoryCount(BaseModel):
    category: str
    count: int


class InstallRequest(_Req):
    accept_capabilities: list[str] = Field(max_length=64)
    config: dict = Field(default_factory=dict)


class InstallUpdateRequest(_Req):
    enabled: bool | None = None
    config: dict | None = None


class InstallUpgradeRequest(_Req):
    accept_capabilities: list[str] = Field(default_factory=list, max_length=64)
    # Target an approved version (pin / roll back); omitted = the live one.
    version: str | None = Field(default=None, min_length=5, max_length=32)
    # Replaces the install config, e.g. when the target version's config schema changed.
    config: dict | None = None


class InstallResponse(BaseModel):
    id: int
    listing_id: int
    listing_slug: str
    listing_name: str
    kind: str
    status: str
    installed_version: str
    published_version: str | None
    update_available: bool
    available_versions: list[str] = Field(default_factory=list)
    config_schema: list[dict] = Field(default_factory=list)
    granted_capabilities: list[str]
    config: dict
    custom_agent_ref: str | None
    workflow_id: int | None
    health_status: str | None
    health_checked_at: datetime | None
    health_detail: str | None
    created_at: datetime


class ReviewRequest(_Req):
    rating: int = Field(ge=1, le=5)
    body: str = Field(default="", max_length=2000)


class ReviewResponse(BaseModel):
    id: int
    listing_id: int
    rating: int
    body: str
    reviewer: str
    created_at: datetime
    updated_at: datetime
    own: bool = False


class ReviewReportRequest(_Req):
    reason: str = Field(min_length=3, max_length=300)


class ReportedReviewResponse(ReviewResponse):
    hidden: bool
    report_count: int
    reasons: list[str]


class ModerationDecision(_Req):
    approve: bool
    note: str | None = Field(default=None, max_length=500)


class ModerationAction(_Req):
    note: str = Field(min_length=3, max_length=500)


class QueueItem(BaseModel):
    version: VersionDetail
    listing: OwnListingResponse
    publisher: PublisherBrief


class ModerationEventResponse(BaseModel):
    id: int
    listing_id: int
    version_id: int | None
    actor_user_id: int | None
    action: str
    note: str | None
    created_at: datetime


class CredentialRequest(_Req):
    api_key: str | None = Field(default=None, min_length=8, max_length=512)
    client_id: str | None = Field(default=None, min_length=1, max_length=256)
    client_secret: str | None = Field(default=None, min_length=1, max_length=512)


class OAuthStartRequest(_Req):
    redirect_uri: str = Field(max_length=500, pattern=r"^https?://\S+$")


class OAuthCallbackRequest(_Req):
    code: str = Field(min_length=1, max_length=2000)
    state: str = Field(min_length=10, max_length=1000)
    redirect_uri: str = Field(max_length=500, pattern=r"^https?://\S+$")


class ConnectionStatus(BaseModel):
    install_id: int
    auth_type: str
    connected: bool
    hint: str | None
    expires_at: datetime | None
    health_status: str | None
    health_checked_at: datetime | None
    health_detail: str | None


class ListingAnalytics(BaseModel):
    listing_id: int
    name: str
    status: str
    active_installs: int
    total_installs: int
    rating_average: float | None
    rating_count: int
    usage_30d: dict[str, int]


class PublisherAnalytics(BaseModel):
    listings: list[ListingAnalytics]
    daily_usage_30d: list[dict]


class ToolInvokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: int = Field(ge=1)
    input: dict = Field(default_factory=dict)


class ToolInvokeResponse(BaseModel):
    sandbox_id: int
    status: str
