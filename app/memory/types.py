from dataclasses import dataclass


@dataclass
class SourceRef:
    """Provenance of a memory, entity or relation: what it was learned
    from. ``source_id`` is the primary key of that thing (a goal run,
    research session, code project, file, conversation...)."""

    source_type: str = "manual"
    source_id: int | None = None
    source_ref: str | None = None
    excerpt: str | None = None
