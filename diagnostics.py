"""Observations, not hardware limits. All thresholds are local to the monitor."""

from collections import deque

from i18n import tr
from XboxTemp import SENSORS

GAP = 15
DEFAULT_LIMIT = 85
DEFAULT_JUMP = 10


class Diagnostics:
    def __init__(self):
        self.limit = DEFAULT_LIMIT
        self.jump = DEFAULT_JUMP
        self.start = None
        self.recent = deque()
        self.active = set()
        self.rates = [None] * 4

    def observe(self, ts, values, fan_target=None):
        if self.recent and not 0 < ts - self.recent[-1][0] <= GAP:
            self.recent.clear()
        if not self.recent:
            self.start = ts
            self.active.clear()
        previous = self.recent[-1] if self.recent else None
        self.recent.append((ts, values))
        while ts - self.recent[0][0] > 30:
            self.recent.popleft()
        base, initial = self.recent[0]
        self.rates = [
            (v - first) * 60 / (ts - base) if ts - base >= 4 else None
            for first, v in zip(initial, values)
        ]

        events = []
        active = set()
        fan_key = ("SMC", "max")
        if fan_target == 100 or (fan_target is None and fan_key in self.active):
            active.add(fan_key)
            if fan_key not in self.active:
                events.append(tr("SMC · цель вентилятора 100 %"))
        for i, (name, value) in enumerate(zip(SENSORS, values)):
            if value < 5 or value > 110:
                key = (name, "range")
                active.add(key)
                if key not in self.active:
                    events.append(
                        tr("{0} · проверь датчик, {1} °C", name, f"{value:.1f}")
                    )
            elif value >= self.limit:
                key = (name, "high")
                active.add(key)
                if key not in self.active:
                    events.append(f"{name} · {value:.1f} °C ≥ {self.limit} °C")
            elif (name, "high") in self.active and value >= self.limit - 2:
                active.add((name, "high"))
            if previous:
                dt = ts - previous[0]
                delta = value - previous[1][i]
                if abs(delta) >= self.jump and dt <= 7.5:
                    events.append(
                        tr("{0} · {1} °C за {2} с", name, f"{delta:+.1f}", f"{dt:.1f}")
                    )
        self.active = active
        return "  /  ".join(events)
