from app.agents.agent_selector import AgentSelector
from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskAnalysisResult, TaskCategory


def _analysis(category: TaskCategory) -> TaskAnalysisResult:
    return TaskAnalysisResult(
        task_category=category,
        complexity=ComplexityLevel.low,
        estimated_risk_level=RiskLevel.low,
    )


def test_coding_category_selects_coder_agent():
    selected = AgentSelector().select(_analysis(TaskCategory.coding))
    assert selected.id == "coder_agent"


def test_research_category_selects_research_agent():
    selected = AgentSelector().select(_analysis(TaskCategory.research))
    assert selected.id == "research_agent"


def test_writing_category_selects_writer_agent():
    selected = AgentSelector().select(_analysis(TaskCategory.writing))
    assert selected.id == "writer_agent"


def test_database_category_selects_database_agent():
    selected = AgentSelector().select(_analysis(TaskCategory.database))
    assert selected.id == "database_agent"


def test_general_category_selects_general_agent():
    selected = AgentSelector().select(_analysis(TaskCategory.general))
    assert selected.id == "general_agent"


def test_selection_is_deterministic_not_random():
    """Same input must always produce the same output -- this is a
    lookup, not a probabilistic/LLM-based decision."""
    analysis = _analysis(TaskCategory.coding)
    selector = AgentSelector()
    results = {selector.select(analysis).id for _ in range(20)}
    assert results == {"coder_agent"}


def test_registry_falls_back_to_general_agent_for_unknown_id():
    from app.agents.registry import get_agent_by_id

    assert get_agent_by_id("some_removed_or_unknown_id").id == "general_agent"
    assert get_agent_by_id(None).id == "general_agent"
