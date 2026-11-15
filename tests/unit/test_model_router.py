from app.agents.model_router import ModelRouter
from app.core.config import get_settings
from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskAnalysisResult, TaskCategory


def _analysis(complexity: ComplexityLevel) -> TaskAnalysisResult:
    return TaskAnalysisResult(
        task_category=TaskCategory.general,
        complexity=complexity,
        estimated_risk_level=RiskLevel.low,
    )


def test_router_selects_configured_model_for_each_complexity_tier():
    settings = get_settings()
    router = ModelRouter(settings)

    assert router.select(_analysis(ComplexityLevel.low)) == settings.model_for_low_complexity
    assert router.select(_analysis(ComplexityLevel.medium)) == settings.model_for_medium_complexity
    assert router.select(_analysis(ComplexityLevel.high)) == settings.model_for_high_complexity


def test_router_respects_differentiated_configuration():
    """Even though the shipped defaults happen to be the same string
    for all three tiers, the mechanism itself must genuinely
    differentiate once an operator configures different models --
    this is what proves it's a real router, not a constant."""
    from app.core.config import Settings

    settings = Settings(
        app_secret_key="x",
        database_url="postgresql+asyncpg://u:p@localhost/db",
        redis_url="redis://localhost/0",
        celery_broker_url="redis://localhost/1",
        openrouter_api_key="k",
        model_for_low_complexity="cheap/model",
        model_for_medium_complexity="mid/model",
        model_for_high_complexity="strong/model",
    )
    router = ModelRouter(settings)

    assert router.select(_analysis(ComplexityLevel.low)) == "cheap/model"
    assert router.select(_analysis(ComplexityLevel.medium)) == "mid/model"
    assert router.select(_analysis(ComplexityLevel.high)) == "strong/model"
