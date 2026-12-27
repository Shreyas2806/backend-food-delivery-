from dataclasses import asdict, dataclass
import time


@dataclass
class RunMetrics:
    started_at: str
    duration_seconds: float
    users: int
    total_requests: int = 0
    failed_requests: int = 0
    invariant_violations: int = 0

    def to_dict(self):
        return asdict(self)


def utc_started_at() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat()
