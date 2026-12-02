"""Auto-stop: stop starter pods that have run longer than a limit, while the console is open."""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QSettings, Signal

from . import format as fmt

if TYPE_CHECKING:
    from .context import AppContext

DEFAULT_HOURS = 4.0


def limit_hours(settings: QSettings) -> float:
    """The configured limit in hours (default 4; 0 means off; bad values fall back to the default)."""
    raw = settings.value("autostop/hours", DEFAULT_HOURS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_HOURS
    if value != value:          # NaN
        return DEFAULT_HOURS
    return max(0.0, value)


def pods_to_stop(pods: list[dict], limit: float, now: datetime | None = None) -> list[dict]:
    """Starter pods in RUNNING state whose uptime exceeds `limit` hours ([] when limit <= 0)."""
    if limit <= 0 or not isinstance(pods, list):
        return []
    result = []
    for pod in pods:
        if not isinstance(pod, dict) or pod.get("starter") is not True or fmt.pod_state(pod) != "RUNNING":
            continue
        uptime = fmt.pod_uptime_seconds(pod, now)
        if uptime is not None and uptime > limit * 3600:
            result.append(pod)
    return result


class AutoStop(QObject):
    """Watches every pod list the context receives and stops over-limit starter pods."""

    stopped = Signal(dict)

    def __init__(self, ctx: AppContext, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._in_flight: set[str] = set()
        ctx.pods_updated.connect(self.evaluate)

    def limit(self) -> float:
        """The current limit in hours."""
        return limit_hours(self.ctx.settings)

    def evaluate(self, pods: list) -> list[str]:
        """Issue `pod_action stop` for each over-limit starter pod not already being stopped."""
        hours = self.limit()
        acted: list[str] = []
        for pod in pods_to_stop(pods, hours):
            pod_id = pod.get("id")
            if not isinstance(pod_id, str) or not pod_id or pod_id in self._in_flight:
                continue
            self._in_flight.add(pod_id)
            acted.append(pod_id)
            name = str(pod.get("name") or pod_id)
            self.ctx.call("pod_action", {"pod_id": pod_id, "action": "stop"},
                          on_ok=lambda _result, p=pod, n=name, i=pod_id: self._stopped(p, n, i, hours),
                          on_error=lambda error, n=name, i=pod_id: self._failed(n, i, error))
        return acted

    def _stopped(self, pod: dict, name: str, pod_id: str, hours: float) -> None:
        self._in_flight.discard(pod_id)
        self.ctx.notify.emit("warning", f"Auto-stopped {name} after it ran longer than {hours:g} h. "
                                        "Its volume still bills until you terminate it.")
        self.stopped.emit(pod)
        self.ctx.refresh_pods()

    def _failed(self, name: str, pod_id: str, error: object) -> None:
        self._in_flight.discard(pod_id)
        message = error.get("message") if isinstance(error, dict) else str(error)
        self.ctx.notify.emit("danger", f"Auto-stop could not stop {name}: {fmt.scrub(str(message))}")
