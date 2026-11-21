"""Print revisions after <from_rev> up to head, oldest first (from the repository's alembic scripts)."""
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory

start = sys.argv[1]
sd = ScriptDirectory.from_config(Config("alembic.ini"))
revs = [r.revision for r in sd.walk_revisions(start, "head") if r.revision != start]
print("\n".join(reversed(revs)))
