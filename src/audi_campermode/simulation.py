"""Offline snapshots: reads do not manufacture new vehicle timestamps."""
from datetime import datetime, timedelta, timezone

from .controller import Clock, Observation


class FakeClock(Clock):
    def __init__(self):
        self.elapsed = 0.0
        self.epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def monotonic(self):
        return self.elapsed

    def utcnow(self):
        return self.epoch + timedelta(seconds=self.elapsed)

    def advance(self, seconds):
        self.elapsed += seconds

    sleep = advance


class SimulatedBackend:
    """Queued vehicle events and cached snapshots, including immediate restart."""
    def __init__(self, clock=None, *, delay=2, battery_percent=80, cycle_minutes=30):
        self.clock = clock or Clock()
        self.delay = delay
        self.battery_percent = battery_percent
        self.cycle_minutes = cycle_minutes
        self.state = "off"
        self.commands = []
        self.events = []
        self.pending = []
        self.end = None
        self._snapshot = Observation("off", self.clock.utcnow(), battery_percent, self.clock.utcnow(), 0)

    def request(self, command):
        if command not in {"start", "stop"}:
            raise ValueError("unsupported_command")
        self.commands.append(command)
        self.events.append(command)
        self.pending.append((self.clock.monotonic() + self.delay, command))

    def request_guarded(self, command, dispatch_guard):
        with dispatch_guard():
            self.request(command)

    def request_current_data(self):
        self.events.append("refresh")
        self.pending.append((self.clock.monotonic() + self.delay, "refresh"))

    def request_current_data_guarded(self, dispatch_guard):
        with dispatch_guard():
            self.request_current_data()

    def read_state(self):
        self.events.append("read")
        now = self.clock.monotonic()
        while self.pending and self.pending[0][0] <= now:
            at, command = self.pending.pop(0)
            if command == "start":
                self.state = "on"
                self.end = at + self.cycle_minutes * 60
            elif command == "stop":
                self.state = "off"
                self.end = None
            if self.end is not None and at >= self.end:
                self.state, self.end = "off", None
            captured = self.clock.utcnow() - timedelta(seconds=now - at)
            remaining = max(0, self.end - at) / 60 if self.end is not None else 0
            self._snapshot = Observation(self.state, captured, self.battery_percent, captured, remaining)
        return self._snapshot
