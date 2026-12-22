"""Input limits, rate limits and HTML cleaning for text that came from visitors or the model."""

import ipaddress
import re
import threading
import time
from collections import deque
from functools import wraps

import markdown
import nh3
from flask import jsonify, request

import tracing

# No links or images: shared answers are public, so they must not carry spam or trackers.
ALLOWED_TAGS = {
    'p', 'br', 'hr', 'strong', 'em', 'b', 'i', 'ul', 'ol', 'li', 'blockquote',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'code', 'pre',
}


class BadInput(ValueError):
    """The visitor sent something we cannot use; the message is safe to show them."""


def markdown_to_safe_html(text: str) -> str:
    """Render Markdown and strip everything but plain formatting tags (no attributes at all)."""
    return nh3.clean(markdown.markdown(text or ''), tags=ALLOWED_TAGS, attributes={})


# Deliberately broad: showing a kind note to someone who did not need it costs little.
_CARE_RE = re.compile(
    r"suicid|kill(?:ing)? (?:myself|me)\b|end (?:my|it) (?:life|all)\b|take my (?:own )?life|want to die|wanna die|"
    r"better off dead|self[- ]?harm|(?:hurt|cut|harm)(?:ing)? myself|(?:don'?t|do not) want to (?:live|be alive)|"
    r"no reason to live|(?:beats?|hits?|abus\w+|rap(?:e|ed|es)|molest\w*|chok\w+|threaten\w*) me\b|"
    r"(?:being|am|was|getting) (?:abused|beaten|raped|molested|trafficked)", re.I)


def needs_care(text: str) -> bool:
    """True when the words suggest the reader may be in danger, so we show where to find help."""
    return bool(_CARE_RE.search(text.replace('\u2019', "'")))


def json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def text_field(data: dict, key: str, label: str, limit: int, required: bool = True) -> str:
    """Read a trimmed text field, rejecting other types and over-long input."""
    value = data.get(key)
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise BadInput(f'{label} must be text.')
    value = value.strip()
    if required and not value:
        raise BadInput(f'{label} is required')
    if len(value) > limit:
        raise BadInput(f'{label} is too long. Please keep it under {limit:,} characters.')
    return value


class RateLimiter:
    """Sliding-window limiter held in memory. Addresses are dropped once their window passes."""

    def __init__(self, limit: int, window: float, clock=time.monotonic):
        self.limit, self.window, self._clock = limit, window, clock
        self._hits, self._lock = {}, threading.Lock()
        self._last_clear = clock()

    def retry_after(self, key: str) -> int:
        """Record a hit; return 0 if allowed, else the seconds to wait."""
        now = self._clock()
        with self._lock:
            if now - self._last_clear > self.window:
                self._last_clear = now
                self._hits = {k: q for k, q in self._hits.items() if q and q[-1] > now - self.window}
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(1, int(hits[0] + self.window - now) + 1)
            hits.append(now)
            return 0


def is_local(address: str) -> bool:
    """
    True for this machine and the local network.

    These are never limited. If the proxy setting were wrong, every visitor would
    share the proxy's address, and limiting it would lock everyone out at once.
    """
    try:
        return ipaddress.ip_address(address).is_private
    except ValueError:
        return True


def limited(limiter: RateLimiter):
    """Answer 429 when one visitor sends too many requests."""
    def decorate(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            address = tracing.client_ip()
            wait = 0 if is_local(address) else limiter.retry_after(address)
            if wait:
                response = jsonify({'error': f'That was a lot of requests at once. Please try again in {wait} seconds.'})
                response.status_code = 429
                response.headers['Retry-After'] = str(wait)
                return response
            return view(*args, **kwargs)
        return wrapper
    return decorate
