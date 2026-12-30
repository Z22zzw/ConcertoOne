#!/usr/bin/env python3
"""Lightweight in-process event bus for SSE streaming and inbox long-polling."""
import threading
from collections import deque


class EventBus:
    """Thread-safe condition-variable broadcaster keeping recent event kinds."""

    def __init__(self, history_size=128):
        self._cond = threading.Condition()
        self._seq = 0
        self._history = deque(maxlen=max(16, int(history_size)))

    @property
    def seq(self):
        with self._cond:
            return self._seq

    def publish(self, kind):
        kind_str = str(kind or "update")
        with self._cond:
            self._seq += 1
            self._history.append((self._seq, kind_str))
            self._cond.notify_all()
            return self._seq

    def _kinds_since(self, after_seq):
        seen = set()
        out = []
        for s, k in self._history:
            if s > after_seq and k not in seen:
                seen.add(k)
                out.append(k)
        return out

    def wait(self, after_seq, timeout=15.0):
        timeout = max(0.0, float(timeout))
        with self._cond:
            if self._seq > after_seq:
                return self._seq, self._kinds_since(after_seq)
            if timeout > 0:
                self._cond.wait(timeout=timeout)
            if self._seq > after_seq:
                return self._seq, self._kinds_since(after_seq)
            return self._seq, []
