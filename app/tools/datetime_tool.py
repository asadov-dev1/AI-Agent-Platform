from datetime import datetime, timezone
from typing import Any

from app.tools.base import Tool, ToolRiskLevel


class CurrentDateTimeTool(Tool):
    id = "current_datetime"
    description = "Returns the current date and time in UTC. Use when the user asks what time/date it is."
    risk_level = ToolRiskLevel.low
    input_schema = {"type": "object", "properties": {}, "required": []}

    async def execute(self, arguments: dict[str, Any]) -> str:
        return datetime.now(timezone.utc).isoformat()
