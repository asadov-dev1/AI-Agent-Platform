"""The catalogue of events a webhook endpoint can subscribe to.

Most are the platform's existing notification kinds (the notification
service is the single place those state changes are announced), plus the
message lifecycle. ``*`` subscribes to everything, including events
added later."""

EVENT_TYPES: dict[str, str] = {
    "message.completed": "An assistant reply finished",
    "message.failed": "An assistant reply failed or was cancelled",
    "workflow.completed": "A workflow run finished successfully",
    "workflow.failed": "A workflow run failed",
    "goal.run": "A goal run finished",
    "monitor.alert": "A monitor detected a significant change",
    "monitor.change": "A monitor detected a change",
    "monitor.recovered": "A monitor recovered",
    "file.failed": "File processing failed",
    "evaluation.completed": "An evaluation run finished",
    "evaluation.failed": "An evaluation run failed",
    "approval.requested": "A tool call is waiting for approval",
    "code.failed": "Code project setup failed",
    "tool_operation.uncertain": "A tool action's outcome is uncertain and needs the owner's check",
}
TEST_EVENT = "webhook.test"
ALL = "*"


def is_valid_subscription(value: str) -> bool:
    return value == ALL or value in EVENT_TYPES
