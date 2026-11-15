"""The usage summary aggregate must compile to valid PostgreSQL: cost_usd is
a decimal *string* column, so summing it needs an explicit CAST to NUMERIC.
A Python ``float`` passed to ``.cast()`` is not a SQLAlchemy type and raised
at statement construction time (audit finding). Compiled without a
database connection on purpose."""
from sqlalchemy.dialects import postgresql

from app.repositories.usage_repository import summary_statement


def test_summary_statement_casts_cost_to_numeric_for_postgresql():
    compiled = str(
        summary_statement(user_id=1).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )

    assert "CAST(usage_records.cost_usd AS NUMERIC(18, 6))" in compiled
    assert "sum(usage_records.total_tokens)" in compiled
    assert "count(usage_records.id)" in compiled
    assert "WHERE usage_records.user_id = 1" in compiled
