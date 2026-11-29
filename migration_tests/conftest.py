# Under pytest-xdist, point this worker at its own database before the
# migration test modules read DATABASE_URL (no-op for serial runs).
# See tests/worker_isolation.py.
from tests import worker_isolation

worker_isolation.apply()
