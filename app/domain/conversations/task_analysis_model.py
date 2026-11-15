import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class TaskCategory(str, enum.Enum):
    coding = "coding"
    research = "research"
    writing = "writing"
    database = "database"
    general = "general"


class ComplexityLevel(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"


class RiskLevel(str, enum.Enum):
    low = "low"
    medium = "medium"
    high = "high"


class TaskAnalysis(Base):
    """Structured output of the Task Analyzer for one user message.

    Deliberately a dedicated table (not a JSONB blob on `messages`) --
    see the architecture decision: task_category/complexity/risk are a
    fixed vocabulary enforced via CHECK constraints, and future
    Performance Intelligence / Agent Evolution work (Master Spec Sec.
    31, 44, 46) needs to GROUP BY / aggregate these fields, which a
    blob makes clumsy. required_agents/required_tools/steps remain
    JSONB since they're genuinely variable-shape list data with no
    relational structure needed yet.
    """

    __tablename__ = "task_analyses"
    __table_args__ = (
        CheckConstraint(
            "task_category IN ('coding','research','writing','database','general')",
            name="ck_task_analyses_category",
        ),
        CheckConstraint(
            "complexity IN ('low','medium','high')", name="ck_task_analyses_complexity"
        ),
        CheckConstraint(
            "estimated_risk_level IN ('low','medium','high')",
            name="ck_task_analyses_risk",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    task_category: Mapped[str] = mapped_column(String(16), nullable=False)
    complexity: Mapped[str] = mapped_column(String(16), nullable=False)
    required_agents: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    required_tools: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    estimated_risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    suggested_execution_steps: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    message = relationship("Message", backref="task_analysis", uselist=False)
