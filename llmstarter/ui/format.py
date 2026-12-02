"""Safe, pure formatting for worker data."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone

BILLING_STATES = frozenset({"RUNNING", "STARTING", "PROVISIONING", "CREATED", "RESTARTING", "INITIALIZING"})
# Known key prefixes, plus any bare 40+ char alphanumeric run (token-like). Runs containing "/", "-"
# or "." (image names, hostnames, URLs) are deliberately not matched.
_SECRETS = re.compile(r"tskey-[A-Za-z0-9-]+|rpa_[A-Za-z0-9]+|dckr_pat_[A-Za-z0-9_-]+"
                      r"|(?<![A-Za-z0-9_])[A-Za-z0-9_+=]{40,}(?![A-Za-z0-9_])")


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def money(value: object, suffix: str = "/hr") -> str:
    """Format a nonnegative hourly price."""
    number = _number(value)
    if number is None or not isinstance(suffix, str):
        return "—"
    digits = f"{number:.3g}" if 0 < number < 0.01 else f"{number:.2f}"
    return f"${digits}{suffix}"


def duration(seconds: object) -> str:
    """Format elapsed seconds compactly."""
    number = _number(seconds)
    if number is None:
        return "—"
    total = int(number)
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds_left = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds_left}s"


def pod_cost(pod: dict) -> float | None:
    """Read either supported pod price field."""
    if not isinstance(pod, dict):
        return None
    for key in ("cost", "costPerHr"):
        value = _number(pod.get(key))
        if value is not None:
            return value
    return None


def pod_state(pod: dict) -> str:
    """Normalize a pod's state."""
    if isinstance(pod, dict):
        for key in ("state", "status"):
            value = pod.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip().upper()
    return "UNKNOWN"


def pod_gpu(pod: dict) -> str:
    """Describe a pod's GPU count and model."""
    gpu = pod.get("gpu") if isinstance(pod, dict) else None
    if not isinstance(gpu, dict):
        return "—"
    name = gpu.get("id")
    if not isinstance(name, str) or not name.strip():
        return "—"
    name = name.strip().removeprefix("NVIDIA ").removeprefix("GeForce ")
    count = _number(gpu.get("count", 1))
    if not name or count is None or count < 1 or not count.is_integer():
        return "—"
    return scrub(f"{int(count)}× {name}")


def parse_iso(text: object) -> datetime | None:
    """Parse an ISO timestamp, treating a missing zone as UTC."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        value = datetime.fromisoformat(text.strip().removesuffix("Z") + ("+00:00" if text.strip().endswith("Z") else ""))
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def pod_uptime_seconds(pod: dict, now: datetime | None = None) -> float | None:
    """Read runtime uptime or derive it from the last start timestamp."""
    if not isinstance(pod, dict) or pod_state(pod) not in BILLING_STATES:
        return None
    runtime = pod.get("runtime")
    uptime = _number(runtime.get("uptime")) if isinstance(runtime, dict) else None
    if uptime is not None:
        return uptime
    started = parse_iso(pod.get("lastStartedAt") or pod.get("startedAt"))
    if started is None or (now is not None and not isinstance(now, datetime)):
        return None
    try:
        current = now if now is not None else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        return max(0.0, (current - started).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


def spend_per_hr(pods: list[dict]) -> float:
    """Sum the known prices of billable pods."""
    if not isinstance(pods, list):
        return 0.0
    total = 0.0
    for pod in pods:
        if pod_state(pod) in BILLING_STATES:
            cost = pod_cost(pod)
            if cost is not None and math.isfinite(total + cost):
                total += cost
    return total


def is_qwen3(model: str) -> bool:
    """Check whether a model belongs to the Qwen3 family."""
    return isinstance(model, str) and model.strip().lower().startswith("qwen3")


def scrub(text: str) -> str:
    """Redact recognizable keys and long token-like strings."""
    return _SECRETS.sub("[redacted]", text) if isinstance(text, str) else ""


def format_cleanup(cleanup: object) -> str:
    """Describe the cleanup steps reported by the worker."""
    if not isinstance(cleanup, dict):
        return ""
    parts: list[str] = []
    for key, label in (("terminate", "Pod terminated"), ("device", "Tailnet device removed")):
        value = cleanup.get(key)
        if isinstance(value, str) and value.startswith("FAILED"):
            parts.append(scrub(value))
        elif key == "device" and isinstance(value, str) and value == "none":
            parts.append("No tailnet device to remove.")
        elif isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            parts.append(f"{label} (HTTP {value}).")
    return " ".join(parts)


def cleanup_failed(cleanup: object) -> bool:
    """Check for a failed cleanup step."""
    return isinstance(cleanup, dict) and any(
        isinstance(value, str) and value.startswith("FAILED") for value in cleanup.values()
    )


def valid_ts_tag(tag: str) -> bool:
    """Validate a nonempty Tailscale ACL tag."""
    return isinstance(tag, str) and re.fullmatch(r"tag:[A-Za-z0-9][A-Za-z0-9-]*", tag) is not None
