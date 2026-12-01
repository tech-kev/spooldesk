"""Reconnect-Backoff: 5 s, 10 s, 20 s, 40 s, dann max. 60 s."""


class Backoff:
    def __init__(self, initial: float = 5.0, maximum: float = 60.0, factor: float = 2.0) -> None:
        self.initial = initial
        self.maximum = maximum
        self.factor = factor
        self.failures = 0
        self.next_delay_hint: float | None = None

    def next(self) -> float:
        delay = min(self.initial * (self.factor ** self.failures), self.maximum)
        self.failures += 1
        self.next_delay_hint = delay
        return delay

    def reset(self) -> None:
        self.failures = 0
        self.next_delay_hint = None
