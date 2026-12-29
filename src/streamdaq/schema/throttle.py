import time
from typing import Any

from streamdaq.schema.check import EverySeconds, SchemaCheck


class Throttle:
    """Keeps only the issues still worth an alert: the first `how_many` of each kind and field.

    The counts live in memory, so they start over when the task restarts.
    """

    def __init__(self, check: SchemaCheck) -> None:
        self.check = check
        # Keyed by (kind, field); `malformed` and `not_an_object` have no field, so per kind
        self.counts: dict[tuple[str, str | None], int] = {}
        self.window_starts: dict[tuple[str, str | None], float] = {}

    def alert(self, issues_of_record: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The issues of one record that still get alerted; none means no alert."""
        return [issue for issue in issues_of_record if self._alert(issue)]

    def _alert(self, issue_of_record: dict[str, Any]) -> bool:
        alert = getattr(self.check.on_violations, f"on_{issue_of_record['kind']}").alert
        if alert is False:
            return False
        if alert.how_many == 0:
            return True

        key = (issue_of_record["kind"], issue_of_record.get("field"))
        if isinstance(alert.reset, EverySeconds):
            now = time.monotonic()
            if now - self.window_starts.setdefault(key, now) >= alert.reset.every_seconds:
                self.window_starts[key] = now
                self.counts[key] = 0

        count = self.counts.get(key, 0)
        if count >= alert.how_many:
            return False
        self.counts[key] = count + 1
        return True
