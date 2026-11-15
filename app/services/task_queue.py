"""The only interface ChatService knows about for background work.

ChatService depends on this Protocol, never on Celery directly. This
is what makes ChatService testable without a running worker: tests
inject a fake TaskQueue that just records calls.
"""
from typing import Protocol


class TaskQueue(Protocol):
    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        """request_id: the originating HTTP request's correlation id
        (Sec. 53 observability), threaded through so worker log lines
        for this task can be traced back to the request that caused
        it -- without this, every worker-side log shows no
        correlation id at all, breaking traceability across the
        async/Celery boundary."""
        ...
