from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.task_analysis_model import TaskAnalysis
from app.schemas.task_analysis import TaskAnalysisResult


class TaskAnalysisRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(self, message_id: int, result: TaskAnalysisResult) -> TaskAnalysis:
        analysis = TaskAnalysis(
            message_id=message_id,
            task_category=result.task_category.value,
            complexity=result.complexity.value,
            required_agents=result.required_agents,
            required_tools=result.required_tools,
            estimated_risk_level=result.estimated_risk_level.value,
            suggested_execution_steps=result.suggested_execution_steps,
        )
        self._session.add(analysis)
        await self._session.flush()
        return analysis

    async def get_by_message_id(self, message_id: int) -> TaskAnalysis | None:
        result = await self._session.execute(
            select(TaskAnalysis).where(TaskAnalysis.message_id == message_id)
        )
        return result.scalar_one_or_none()
