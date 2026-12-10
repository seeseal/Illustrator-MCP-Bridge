"""Job identity and retention limits, read from ``jobs.json`` (H1, H2).

One language-neutral source for the service and the host. The service reads it here. The host
runtime (``resources/scripts/host_runtime.jsx``) cannot load files and must stay
dependency-free, so it keeps literals that ``tests/test_job_limits_source.py`` checks against
this file. ``docs/EXECUTION_MODEL.md`` states what the limits mean.
"""
import json
from pathlib import Path

_SOURCE = json.loads(Path(__file__).with_name("jobs.json").read_text(encoding="utf-8"))

#: A caller-chosen job ID: what the service's argument models and the host ledger accept.
JOB_ID_PATTERN: str = _SOURCE["jobIdPattern"]

#: The service keeps a finished job's record this long, and at most this many records.
SERVICE_RETENTION_SECONDS: float = float(_SOURCE["service"]["retentionSeconds"])
SERVICE_MAX_RECORDS: int = int(_SOURCE["service"]["maxRecords"])
#: Jobs that may wait for the execution slot before a submission is refused.
SERVICE_MAX_QUEUE_DEPTH: int = int(_SOURCE["service"]["maxQueueDepth"])

#: The host ledger's limits. After a service restart they are the only deduplication left.
HOST_RETENTION_SECONDS: float = float(_SOURCE["host"]["retentionSeconds"])
HOST_MAX_RECORDS: int = int(_SOURCE["host"]["maxRecords"])
