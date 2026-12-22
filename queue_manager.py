import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager


class QueueFull(Exception):
    """Too many people are already waiting."""


class QueueTimeout(Exception):
    """The request waited too long for its turn."""


class RequestQueue:
    """
    Thread-safe queue that lets one LLM request run at a time.

    The line is bounded: every waiter holds a web server thread, so an endless
    line would stop the ordinary pages from loading too. One visitor (owner) can
    hold only a few places, so nobody can keep everyone else out.
    """

    def __init__(self, max_waiting: int = 6, max_wait: float = 180.0, per_owner: int = 2):
        self.max_waiting = max_waiting
        self.max_wait = max_wait
        self.per_owner = per_owner
        self._owners = {}  # request ID -> owner
        self._queue = deque()
        self._current_processing = None
        self._lock = threading.Lock()

    def join(self, owner: str = None, only_if_idle: bool = False) -> str:
        """
        Add a request to the queue and return its ID. Raises QueueFull.

        Background work passes only_if_idle, so it never takes a place from a person.
        """
        req_id = str(uuid.uuid4())
        with self._lock:
            if len(self._queue) >= self.max_waiting:
                raise QueueFull()
            if only_if_idle and (self._queue or self._current_processing):
                raise QueueFull()
            if owner and list(self._owners.values()).count(owner) >= self.per_owner:
                raise QueueFull()
            self._queue.append(req_id)
            if owner:
                self._owners[req_id] = owner
        return req_id

    def leave(self, req_id: str):
        """Remove a request from the queue or finish processing."""
        with self._lock:
            self._owners.pop(req_id, None)
            if self._current_processing == req_id:
                self._current_processing = None
            elif req_id in self._queue:
                self._queue.remove(req_id)

    def get_position(self, req_id: str) -> int:
        """Return the 1-based place in line, 0 while processing, -1 if unknown."""
        with self._lock:
            if self._current_processing == req_id:
                return 0
            try:
                return self._queue.index(req_id) + 1
            except ValueError:
                return -1

    def is_turn(self, req_id: str) -> bool:
        """Start this request if nothing is running and it is first in line."""
        with self._lock:
            if self._current_processing is None and self._queue and self._queue[0] == req_id:
                self._current_processing = req_id
                self._queue.popleft()
                return True
            return False

    def wait_updates(self, req_id: str, interval: float = 0.5):
        """Yield the place in line until it is this request's turn. Raises QueueTimeout."""
        deadline = time.monotonic() + self.max_wait
        while not self.is_turn(req_id):
            if time.monotonic() > deadline:
                raise QueueTimeout()
            yield self.get_position(req_id)
            time.sleep(interval)

    @contextmanager
    def slot(self, owner: str = None, only_if_idle: bool = False):
        """Wait for a turn, hold it for the block, and yield the seconds spent waiting."""
        started = time.monotonic()
        req_id = self.join(owner, only_if_idle)
        try:
            for _ in self.wait_updates(req_id, interval=0.1):
                pass
            yield time.monotonic() - started
        finally:
            self.leave(req_id)
