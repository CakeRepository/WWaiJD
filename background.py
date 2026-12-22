"""Writes missing AI text in the background, so opening a page never waits on the model."""

import threading
import time

from queue_manager import QueueFull, QueueTimeout


class BackgroundWriter:
    """
    Runs one job at a time and waits after a failure before trying again.

    A job that is turned away is simply asked for again by the next visit.
    """

    def __init__(self, retry_after: float = 900.0, clock=time.monotonic):
        self.retry_after, self._clock = retry_after, clock
        self._running, self._not_before = set(), {}
        self._lock = threading.Lock()

    def request(self, key: str, work) -> bool:
        """Start work() unless a job is running or this one failed recently. Returns whether it started."""
        with self._lock:
            if self._running or self._clock() < self._not_before.get(key, 0):
                return False
            self._running.add(key)
        threading.Thread(target=self._run, args=(key, work), daemon=True, name=f'write-{key}').start()
        return True

    def _run(self, key, work):
        try:
            work()
            with self._lock:
                self._not_before.pop(key, None)
        except Exception as e:
            busy = isinstance(e, (QueueFull, QueueTimeout))
            print(f"[!] Background job {key} failed: {type(e).__name__}: {e}", flush=True)
            with self._lock:
                self._not_before[key] = self._clock() + (30 if busy else self.retry_after)
        finally:
            with self._lock:
                self._running.discard(key)
