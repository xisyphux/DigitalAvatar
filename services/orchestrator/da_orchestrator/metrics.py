"""Minimal in-process metrics (counters + sliding-window latency summaries)."""

from __future__ import annotations

import threading
from collections import defaultdict, deque


def _quantile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, round(q * (len(sorted_values) - 1))))
    return sorted_values[idx]


class Metrics:
    def __init__(self, window: int = 1000) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._samples: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=window))
        self._gauges: dict[str, float] = {}

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        with self._lock:
            self._counters[(name, tuple(sorted(labels.items())))] += value

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            self._samples[name].append(value)

    def set_gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def counter(self, name: str, **labels: str) -> float:
        with self._lock:
            return self._counters.get((name, tuple(sorted(labels.items()))), 0.0)

    def summary(self, name: str) -> dict[str, float]:
        with self._lock:
            values = sorted(self._samples.get(name, ()))
        return {
            "count": float(len(values)),
            "p50": _quantile(values, 0.5),
            "p95": _quantile(values, 0.95),
            "max": values[-1] if values else 0.0,
        }

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            counters = {
                name + ("{" + ",".join(f"{k}={v}" for k, v in labels) + "}" if labels else ""): value
                for (name, labels), value in self._counters.items()
            }
            names = list(self._samples)
            gauges = dict(self._gauges)
        return {"counters": counters, "gauges": gauges, "summaries": {n: self.summary(n) for n in names}}

    def prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            counters = list(self._counters.items())
            gauges = list(self._gauges.items())
            names = list(self._samples)
        for (name, labels), value in sorted(counters):
            label_str = ",".join(f'{k}="{v}"' for k, v in labels)
            lines.append(f"da_{name}{{{label_str}}} {value}" if label_str else f"da_{name} {value}")
        for name, value in sorted(gauges):
            lines.append(f"da_{name} {value}")
        for name in sorted(names):
            s = self.summary(name)
            for q in ("p50", "p95"):
                lines.append(f'da_{name}{{quantile="{q[1:]}"}} {s[q]}')
            lines.append(f"da_{name}_count {s['count']}")
        return "\n".join(lines) + "\n"
