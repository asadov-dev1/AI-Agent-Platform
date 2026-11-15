"""Intelligent Agent Selection (Master Spec Sec. 22).

TaskAnalysis -> selected AgentDefinition. Deterministic, not
LLM-based: the mapping from task_category to agent role is a fixed,
known rule (coding -> Coder Agent, etc.), and Sec. 3's own principle
("prefer deterministic/structured logic where possible") applies
directly -- there is no ambiguity here an LLM call would resolve
better than a lookup table, so adding one would be an unjustified
extra network call and failure mode.

This is intentionally a separate component from TaskAnalyzer: the
Analyzer's job is User Task -> Structured Analysis ONLY (Sec. 20
explicitly forbids it from choosing an agent). Selection is a
distinct responsibility that consumes the analysis after the fact.
"""
from app.agents.registry import AgentDefinition, get_agent_for_category
from app.schemas.task_analysis import TaskAnalysisResult


class AgentSelector:
    def select(self, analysis: TaskAnalysisResult) -> AgentDefinition:
        return get_agent_for_category(analysis.task_category)
