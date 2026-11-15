"""Shared, validated request-parameter types.

Integer ids in this schema are PostgreSQL INTEGER (int4) columns. A
syntactically valid but out-of-range id (e.g. 2**31) would otherwise
pass FastAPI validation and make the database driver raise on bind,
surfacing as an HTTP 500 instead of a 422. Rejecting it at the API
boundary keeps client mistakes (and probing) out of the error logs and
the database.
"""
from typing import Annotated

from fastapi import Path, Query

POSTGRES_INTEGER_MAX = 2_147_483_647

# Keyset-pagination cursor: "return items with an id strictly below this".
BeforeIdQuery = Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)]

ConversationIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]

# Keyset-pagination cursor for ascending feeds: "items with an id above this"
# (0 = from the beginning).
AfterIdQuery = Annotated[int, Query(ge=0, le=POSTGRES_INTEGER_MAX)]

ExecutionIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]

# Event-log cursor: "events with a sequence above this" (0 = from the start).
AfterSequenceQuery = Annotated[int, Query(ge=0, le=POSTGRES_INTEGER_MAX)]
