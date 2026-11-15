"""Celery-backed implementation of services.task_queue.TaskQueue.

This is the only file that connects the service layer to Celery. If
Celery were ever replaced, only this adapter and celery_app.py/tasks.py
would need to change -- ChatService is untouched.
"""
from app.workers.celery_app import celery_app


class CeleryTaskQueue:
    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        celery_app.send_task(
            "app.workers.tasks.process_chat_message", args=[message_id, request_id]
        )
