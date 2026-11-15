"""Shared fixtures for integration tests.

Provider isolation itself is suite-wide and strict: see the
``_no_live_llm_provider_calls`` fixture in ``tests/conftest.py`` and
``tests/llm_provider_guard.py``.
"""
from unittest.mock import AsyncMock

import pytest

from app.schemas.review import ReviewResult
from app.workers import tasks as tasks_module


@pytest.fixture
def approving_reviewer(monkeypatch) -> AsyncMock:
    """Scripts the worker's self-review step to approve the draft.

    Worker tests that fake only ``BaseAgent.respond_with_tools`` still
    run the real ``SelfReviewingExecutor`` when ``ENABLE_SELF_REVIEW`` is
    true, and its ``Reviewer`` would call the LLM provider. Such tests
    are about something other than review, so they request this fixture
    to make the review outcome explicit and deterministic: a genuine
    ``ReviewResult(passed=True)``, i.e. the draft ships unchanged.

    Deliberately NOT autouse: tests of the review loop itself script
    ``OpenRouterClient.complete`` and must run the real ``Reviewer``.
    The mock is returned so a test can inspect the review calls.
    """
    review = AsyncMock(return_value=ReviewResult(passed=True, feedback=""))
    monkeypatch.setattr(tasks_module.Reviewer, "review", review)
    return review
