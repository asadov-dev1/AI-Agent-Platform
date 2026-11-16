"""Importing this package registers every background job handler."""
from app.workers.job_handlers import file_processing  # noqa: F401
from app.workers.job_handlers import media_processing  # noqa: F401
from app.workers.job_handlers import workflow_run  # noqa: F401
from app.workers.job_handlers import evaluation_run  # noqa: F401
from app.workers.job_handlers import code_jobs  # noqa: F401
from app.workers.job_handlers import memory_jobs  # noqa: F401
