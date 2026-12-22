"""
Request and AI-job tracing.

Writes one JSON line per page request and per AI job to logs/traffic.jsonl, so
"what just connected to Ollama?" can be answered with traffic_report.py.

What is deliberately NOT written: IP addresses, query strings (they can hold a
visitor's question), request bodies, cookies and prompts. Visitors are counted
with a hash whose key is random, kept only in memory and replaced every day.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from flask import g, has_request_context, request

LOG_DIR = Path(os.getenv('WWAIJD_LOG_DIR', Path(__file__).parent / 'logs'))
LOG_NAME = 'traffic.jsonl'

_NAMED_BOTS = re.compile(
    r'(googlebot|bingbot|gptbot|chatgpt-user|oai-searchbot|claudebot|perplexitybot|bytespider|'
    r'applebot|duckduckbot|yandexbot|baiduspider|petalbot|amazonbot|ahrefsbot|semrushbot|'
    r'mj12bot|dotbot|facebookexternalhit|meta-externalagent|ccbot|twitterbot|slackbot|discordbot)', re.I)
_GENERIC_BOTS = re.compile(
    r'bot\b|crawl|spider|slurp|scrap|headless|curl|wget|python|httpx|aiohttp|go-http|java/|okhttp|libwww|scan|monitor', re.I)

_logger = logging.getLogger('wwaijd.traffic')
_logger.propagate = False
_logger.setLevel(logging.INFO)
_setup_lock = threading.Lock()
_salt_lock = threading.Lock()
_salt = {'day': None, 'key': b''}
_last_ai_job = None
_handler = None  # Our own flag: other libraries may add handlers to the logger


def _open_log() -> None:
    global _handler
    if _handler:
        return
    with _setup_lock:
        if _handler:
            return
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(LOG_DIR / LOG_NAME, maxBytes=5_000_000, backupCount=10, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(message)s'))
        except OSError as e:
            print(f"[!] Traffic log unavailable: {e}", flush=True)
            handler = logging.NullHandler()
        _logger.addHandler(handler)
        _handler = handler


def write(event: str, **fields) -> None:
    """Append one event. Tracing must never break a page, so failures are swallowed."""
    try:
        _open_log()
        record = {'time': datetime.now().astimezone().isoformat(timespec='milliseconds'), 'event': event}
        record.update({k: v for k, v in fields.items() if v is not None})
        _logger.info(json.dumps(record, ensure_ascii=False))
    except Exception as e:
        print(f"[!] Could not write trace: {e}", flush=True)


def classify_agent(user_agent: str) -> str:
    """Return a bot's name, 'bot' for an unnamed one, or 'browser'. Bots that lie look like browsers."""
    if not user_agent:
        return 'bot'
    named = _NAMED_BOTS.search(user_agent)
    if named:
        return named.group(1).lower()
    return 'bot' if _GENERIC_BOTS.search(user_agent) else 'browser'


def client_ip() -> str:
    """The visitor's address. Waitress has already replaced a trusted proxy's address with the visitor's."""
    return request.remote_addr or ''


def _visitor_hash() -> str:
    today = datetime.now().date()
    with _salt_lock:
        if _salt['day'] != today:
            _salt['day'], _salt['key'] = today, secrets.token_bytes(32)
        key = _salt['key']
    source = f"{client_ip()}|{request.headers.get('User-Agent', '')}"
    return hmac.new(key, source.encode('utf-8', 'replace'), hashlib.sha256).hexdigest()[:12]


def _referrer_host():
    try:
        return urlsplit(request.referrer).hostname if request.referrer else None
    except ValueError:
        return None


def init_app(app) -> None:
    """Give every request an ID and log it when its response has been fully sent."""

    @app.before_request
    def _start():
        g.request_id = uuid.uuid4().hex[:12]
        g.started = time.perf_counter()
        g.agent = classify_agent(request.headers.get('User-Agent', ''))

    @app.after_request
    def _finish(response):
        request_id = getattr(g, 'request_id', None)
        if not request_id:
            return response
        response.headers['X-Request-ID'] = request_id
        if request.path.startswith(('/static/', '/img/')) and response.status_code < 400:
            return response
        started = g.started
        fields = dict(
            id=request_id, method=request.method, path=request.path[:200],
            route=request.url_rule.rule if request.url_rule else None,
            status=response.status_code, agent=g.agent, visitor=_visitor_hash(),
            referrer=_referrer_host())
        # Logged on close so a streamed answer records its whole duration.
        response.call_on_close(
            lambda: write('request', ms=round((time.perf_counter() - started) * 1000), **fields))
        return response


def last_ai_job():
    """When the last AI job ended and whether it worked, or None since the last start."""
    return _last_ai_job


class Job:
    """Outcome of one AI job; mark it failed when the pipeline reports an error without raising."""

    def __init__(self):
        self.ok = True
        self.error = None

    def fail(self, reason: str) -> None:
        self.ok, self.error = False, reason


@contextmanager
def ai_job(kind: str, waited: float = 0.0, request_id: str = None):
    """Log one AI job: what asked for it, how long it waited and ran, and whether it worked."""
    global _last_ai_job
    if request_id is None and has_request_context():
        request_id = getattr(g, 'request_id', None)
    job, started = Job(), time.perf_counter()
    try:
        yield job
    except GeneratorExit:
        job.fail('visitor left')
        raise
    except Exception as e:
        job.fail(f'{type(e).__name__}: {str(e)[:200]}')
        raise
    finally:
        if job.error != 'visitor left':
            _last_ai_job = {'ok': job.ok, 'time': datetime.now().astimezone().isoformat(timespec='seconds')}
        write('ai', kind=kind, id=request_id, ok=job.ok, error=job.error,
              waited_ms=round(waited * 1000), ms=round((time.perf_counter() - started) * 1000))
