"""
Athelstan - Flask Application
Main web server that connects the frontend to the RAG pipeline
"""

import os
import sys

# Force unbuffered output and UTF-8 encoding to prevent Windows unicode crashes
os.environ['PYTHONUNBUFFERED'] = '1'
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(line_buffering=True, encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(line_buffering=True, encoding='utf-8')

import json
import math
import random
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from flask import (
    Flask, Response, abort, g, jsonify, redirect, render_template, request,
    send_from_directory, url_for,
)
from markupsafe import Markup
from waitress import serve

import database
import tracing
from background import BackgroundWriter
from bible_utils import (
    build_bible_index, get_available_versions, get_verses_for_chapter, normalize_book_name,
)
from json_bible_utils import BOOK_ORDER, get_testament
from queue_manager import QueueFull, QueueTimeout, RequestQueue
from rag_pipeline import DEFAULT_MODE, MODE_INSTRUCTIONS, BibleRAG
from safety import (
    BadInput, RateLimiter, is_local, json_body, limited, markdown_to_safe_html, needs_care, text_field,
)

app = Flask(__name__, static_folder='static')
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024
tracing.init_app(app)

SITE_URL = os.getenv('WWAIJD_SITE_URL', 'https://wwaijd.org').rstrip('/')
MAX_QUESTION = 2000
request_queue = RequestQueue()
writer = BackgroundWriter()

# Per visitor. One answer takes the model many seconds, so these only stop floods.
ai_limit = RateLimiter(20, 600)
search_limit = RateLimiter(30, 300)
post_limit = RateLimiter(10, 3600)
pray_limit = RateLimiter(30, 600)

AI_DOWN = 'Athelstan could not answer just now. Please try again in a few minutes.'
AI_BUSY = 'Many people are asking right now. Please try again in a minute.'

BIBLE_DATA_DIR = (Path(__file__).parent / 'bible-data').resolve()

# Initialize Bible Index
BIBLE_INDICES = {}
DEFAULT_VERSION = 'kjv'

try:
    for _version in get_available_versions(BIBLE_DATA_DIR):
        print(f"Building index for {_version}...", flush=True)
        BIBLE_INDICES[_version] = build_bible_index(BIBLE_DATA_DIR, version=_version)
    if not BIBLE_INDICES:
        print("[!] Warning: No bible versions found in bible-data", flush=True)
        print("   Run 'python download_bibles.py' to download Bible versions", flush=True)
    elif DEFAULT_VERSION not in BIBLE_INDICES:
        DEFAULT_VERSION = next(iter(BIBLE_INDICES))
    print(f"[OK] Bible index built for {len(BIBLE_INDICES)} version(s)", flush=True)
except Exception as e:
    print(f"[!] Warning: Could not build Bible index: {e}", flush=True)

# Initialize RAG pipeline
try:
    rag = BibleRAG()
    print("[OK] RAG pipeline initialized successfully", flush=True)
except Exception as e:
    print(f"[!] Warning: Could not initialize RAG pipeline: {e}", flush=True)
    print("Make sure you've run 'python build_embeddings.py' first!", flush=True)
    rag = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def site_url(endpoint: str, **values) -> str:
    """The public address of a page, whatever host the request came in on."""
    return SITE_URL + url_for(endpoint, **values)


def _safe_int(value: Any) -> Optional[int]:
    """Convert a value to int, or return None."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalize_mode(mode_raw: Any) -> str:
    """Return a supported focus mode, or the default."""
    mode_key = str(mode_raw or '').strip().lower()
    return mode_key if mode_key in MODE_INSTRUCTIONS else DEFAULT_MODE


def known_version(value: Any) -> Optional[str]:
    """Return the version code if we have that translation. Never build a path from anything else."""
    code = str(value or DEFAULT_VERSION).strip().lower()
    return code if code in BIBLE_INDICES else None


def chapter_verses(version: str, book: str, chapter: int):
    """Return [(number, text)] for a chapter, or [] when it does not exist."""
    book = normalize_book_name(book)
    if version not in BIBLE_INDICES or book not in BOOK_ORDER:
        return []
    return [(int(n), text) for n, text in get_verses_for_chapter(version, book, chapter, BIBLE_DATA_DIR)]


def verse_range(version: str, book: str, chapter: int, start: int, end: int):
    return [(n, text) for n, text in chapter_verses(version, book, chapter) if start <= n <= end]


def available_versions():
    """Translations for menus, KJV first."""
    versions = [{'code': c, 'name': VERSION_NAMES.get(c, c.upper()), 'short': c.upper()} for c in BIBLE_INDICES]
    return sorted(versions, key=lambda v: (v['code'] != 'kjv', v['name']))


def get_next_prev_chapters(book_name, chapter_num, version):
    """Get the previous and next chapter as (book, chapter) pairs."""
    chapters = [(book['name'], int(chapter['number']))
                for testament in BIBLE_INDICES.get(version, [])
                for book in testament['books'] for chapter in book['chapters']]
    try:
        i = chapters.index((normalize_book_name(book_name), chapter_num))
    except ValueError:
        return None, None
    return (chapters[i - 1] if i > 0 else None), (chapters[i + 1] if i + 1 < len(chapters) else None)


_BOOK_PATTERN = '|'.join(
    re.escape(name).replace(r'\ ', r'\s*') if name[0].isdigit() else re.escape(name)
    for name in sorted(BOOK_ORDER + ['Psalm', 'Song of Songs'], key=len, reverse=True))
_REFERENCE_RE = re.compile(rf'\b({_BOOK_PATTERN})\s+(\d{{1,3}}):(\d{{1,3}})(?:\s*[-–]\s*(\d{{1,3}}))?')
_PLAN_REF_RE = re.compile(r'^(.+?)\s+(\d+)(?::(\d+)(?:-(\d+))?)?$')


def linkify_bible_references(html: str, version: str = DEFAULT_VERSION) -> str:
    """Link references such as "John 3:16" in already-cleaned HTML, leaving the tags alone."""
    def link(match):
        book, chapter, start, _ = match.groups()
        href = f"/bible/{version}/{quote(normalize_book_name(book))}/{chapter}#{start}"
        return f'<a href="{href}" class="bible-ref-link">{match.group(0)}</a>'

    parts = re.split(r'(<[^>]*>)', html)
    return ''.join(p if p.startswith('<') else _REFERENCE_RE.sub(link, p) for p in parts)


# ---------------------------------------------------------------------------
# Every response
# ---------------------------------------------------------------------------

@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Content-Security-Policy', (
        "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'self'"))
    return response


@app.errorhandler(BadInput)
def bad_input(e):
    return jsonify({'error': str(e)}), 400


def _error_page(status, title, message):
    if request.path.startswith('/api/'):
        return jsonify({'error': title}), status
    return render_template('error.html', title=title, message=message,
                           request_id=getattr(g, 'request_id', None)), status


@app.errorhandler(404)
def not_found(e):
    return _error_page(404, 'Page not found', 'We could not find that page. It may have moved, or the address may have a typo.')


@app.errorhandler(413)
def too_large(e):
    return _error_page(413, 'That was too long to send', 'Please shorten it and try again.')


@app.errorhandler(500)
def server_error(e):
    return _error_page(500, 'Something went wrong', 'The problem is on our side. Please try again in a few minutes.')


# ---------------------------------------------------------------------------
# Home and static files
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    """Serve the main page. Only browsers count as visits; crawlers do not."""
    if g.agent == 'browser':
        try:
            database.increment_visit_count()
        except Exception as e:
            print(f"Error incrementing visit count: {e}")
    initial_query = request.args.get('q') or request.args.get('question') or request.args.get('query') or ''
    return render_template('index.html', initial_query=initial_query[:MAX_QUESTION], versions=available_versions())


@app.route('/privacy')
def privacy():
    return render_template('privacy.html')


@app.route('/how-it-works')
def how_it_works():
    return render_template('how_it_works.html', versions=available_versions())


@app.route('/static/how-it-works.html')
def old_how_it_works():
    return redirect(url_for('how_it_works'), 301)


@app.route('/api/stats', methods=['GET'])
def get_stats():
    return jsonify({'visits': database.get_visit_count()})


@app.route('/static/bible.html')
@app.route('/static/passage.html')
def old_reader():
    """The first Bible reader lived here; send old links to the current one."""
    version, book, chapter = request.args.get('version'), request.args.get('book'), request.args.get('chapter')
    parts = request.args.get('path', '').strip('/').split('/')
    if len(parts) >= 3:
        version, book, chapter = parts[:3]
    chapter = _safe_int(chapter)
    if book and chapter and normalize_book_name(book) in BOOK_ORDER:
        return redirect(chapter_url(known_version(version) or DEFAULT_VERSION, normalize_book_name(book), chapter), 301)
    return redirect(url_for('bible_index_default'), 301)


@app.route('/robots.txt')
def robots():
    return send_from_directory('static', 'robots.txt')


@app.route('/llms.txt')
def llms_txt():
    return send_from_directory('static', 'llms.txt', mimetype='text/markdown; charset=utf-8')


@app.route('/llms-full.txt')
def llms_full_txt():
    return send_from_directory('static', 'llms-full.txt', mimetype='text/markdown; charset=utf-8')


@app.route('/img/<path:path>')
def serve_image(path):
    return send_from_directory('img', path)


# ---------------------------------------------------------------------------
# AI answers
# ---------------------------------------------------------------------------

class RecentAnswers:
    """
    Answers this server just wrote, held in memory for an hour.

    Sharing takes an answer's ID rather than its text, so nobody can publish
    words on this site that Athelstan did not write.
    """

    def __init__(self, limit: int = 300, max_age: float = 3600):
        self._items, self._lock = OrderedDict(), threading.Lock()
        self._limit, self._max_age, self._alarm = limit, max_age, None

    def add(self, **answer) -> str:
        answer_id = secrets.token_urlsafe(12)
        with self._lock:
            self._items[answer_id] = {**answer, 'at': time.monotonic()}
            while len(self._items) > self._limit:
                self._items.popitem(last=False)
            self._set_alarm()
        return answer_id

    def get(self, answer_id):
        with self._lock:
            self._forget_old()
            return self._items.get(answer_id) if isinstance(answer_id, str) else None

    def _forget_old(self):
        oldest = time.monotonic() - self._max_age
        while self._items and next(iter(self._items.values()))['at'] <= oldest:
            self._items.popitem(last=False)

    def _set_alarm(self):
        """Forget answers on time even if nobody visits: the privacy page promises it."""
        if self._alarm or not self._items:
            return
        wait = next(iter(self._items.values()))['at'] + self._max_age - time.monotonic()
        self._alarm = threading.Timer(max(wait, 0) + 0.05, self._ring)
        self._alarm.daemon = True
        self._alarm.start()

    def _ring(self):
        with self._lock:
            self._alarm = None
            self._forget_old()
            self._set_alarm()


recent_answers = RecentAnswers()


def read_version(data: dict) -> str:
    version = known_version(data.get('version'))
    if not version:
        raise BadInput('That Bible translation is not available here.')
    return version


def queue_owner():
    """Whose place in line this is. None (no limit) for local addresses, as with the rate limits."""
    address = tracing.client_ip()
    return None if is_local(address) else address


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _stream(kind: str, question: str, passages_for, prompt_for, temperature: float,
            mode: str = DEFAULT_MODE, version: Optional[str] = None, on_done=None, top_p=None):
    """
    Answer as Server-Sent Events: queue_update, care, passages, chunk, then done or error.

    Shared by questions, studies, prayers and parables, which differ only in prompt.
    """
    if not rag:
        return jsonify({'error': AI_DOWN}), 503
    request_id, owner = g.request_id, queue_owner()

    def generate():
        ticket, started, text = None, time.monotonic(), []
        try:
            if needs_care(question):
                yield _sse('care', {})
            ticket = request_queue.join(owner)
            for position in request_queue.wait_updates(ticket):
                yield _sse('queue_update', {'position': position})
            with tracing.ai_job(kind, time.monotonic() - started, request_id):
                passages = passages_for()
                yield _sse('passages', {'passages': passages, 'mode': mode, 'version': version or DEFAULT_VERSION})
                if not passages:
                    yield _sse('error', {'error': 'I could not find passages that fit. Please try other words.'})
                    return
                for chunk in rag.stream_text(prompt_for(passages), temperature, top_p):
                    text.append(chunk)
                    # The comment keeps the connection alive and shows when the visitor has left.
                    yield _sse('chunk', {'text': chunk}) if chunk else ': waiting\n\n'
                if not ''.join(text).strip():
                    raise RuntimeError('the model returned no text')
            done = {'done': True, 'mode': mode}
            if kind == 'ask':
                done['answer_id'] = recent_answers.add(
                    question=question, answer=''.join(text).strip(), passages=passages, mode=mode)
            if on_done:
                done.update(on_done())
            yield _sse('done', done)
        except (QueueFull, QueueTimeout) as e:
            tracing.write('ai', kind=kind, id=request_id, ok=False, error=type(e).__name__)
            yield _sse('error', {'error': AI_BUSY})
        except Exception as e:
            print(f"[!] {kind} failed ({request_id}): {type(e).__name__}: {e}", flush=True)
            yield _sse('error', {'error': AI_DOWN})
        finally:
            if ticket:
                request_queue.leave(ticket)

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


def _blocking(kind: str, work):
    """Run one AI job and answer with JSON."""
    if not rag:
        return jsonify({'error': AI_DOWN}), 503
    try:
        with request_queue.slot(queue_owner()) as waited, tracing.ai_job(kind, waited):
            return jsonify(work())
    except (QueueFull, QueueTimeout) as e:
        tracing.write('ai', kind=kind, id=g.request_id, ok=False, error=type(e).__name__)
        return jsonify({'error': AI_BUSY}), 503
    except Exception as e:
        print(f"[!] {kind} failed ({g.request_id}): {type(e).__name__}: {e}", flush=True)
        return jsonify({'error': AI_DOWN}), 502


@app.route('/api/ask', methods=['POST'])
@limited(ai_limit)
def ask_question():
    """Answer {"question", "mode"?, "version"?} with {"answer", "passages", "mode", "version"}."""
    data = json_body()
    question = text_field(data, 'question', 'Question', MAX_QUESTION)
    mode, version = normalize_mode(data.get('mode')), read_version(data)
    return _blocking('ask', lambda: {**rag.ask(question, mode=mode, version=version), 'version': version})


@app.route('/api/ask-stream', methods=['POST'])
@limited(ai_limit)
def ask_question_stream():
    """Like /api/ask, but streamed. The done event carries an answer_id for /api/share."""
    data = json_body()
    question = text_field(data, 'question', 'Question', MAX_QUESTION)
    mode, version = normalize_mode(data.get('mode')), read_version(data)
    return _stream('ask', question, lambda: rag.retrieve_passages(question, version=version),
                   lambda passages: rag.answer_prompt(question, passages, mode, version),
                   temperature=0.85, top_p=0.92, mode=mode, version=version)


def _topic_routes(kind: str, field: str, label: str, temperature: float):
    """Register /api/<kind> and /api/<kind>-stream for a tool that turns a topic into text."""
    def prompt_for(topic):
        return lambda passages: getattr(rag, f'{kind}_prompt')(topic, passages)

    def plain():
        topic = text_field(json_body(), field, label, MAX_QUESTION)
        return _blocking(kind, lambda: getattr(rag, f'generate_{kind}')(topic))

    def stream():
        topic = text_field(json_body(), field, label, MAX_QUESTION)
        return _stream(kind, topic, lambda: rag.retrieve_passages(topic, version=DEFAULT_VERSION),
                       prompt_for(topic), temperature)

    app.add_url_rule(f'/api/{kind}', f'generate_{kind}', limited(ai_limit)(plain), methods=['POST'])
    app.add_url_rule(f'/api/{kind}-stream', f'generate_{kind}_stream', limited(ai_limit)(stream), methods=['POST'])


_topic_routes('study', 'topic', 'Topic', 0.7)
_topic_routes('prayer', 'request', 'Prayer request', 0.8)
_topic_routes('parable', 'topic', 'Topic', 0.8)


@app.route('/api/quiz', methods=['POST'])
@limited(ai_limit)
def generate_quiz():
    topic = text_field(json_body(), 'topic', 'Topic', 200, required=False)
    return _blocking('quiz', lambda: rag.generate_quiz(topic or None))


@app.route('/api/search', methods=['POST'])
@limited(search_limit)
def search_bible():
    """Find passages by meaning, without generating text."""
    query = text_field(json_body(), 'query', 'Search', MAX_QUESTION)

    def work():
        passages = rag.retrieve_passages(query, version=DEFAULT_VERSION, suggest=False)
        return {'passages': passages, 'count': len(passages)}
    return _blocking('search', work)


# Version display names mapping (KISS - single source of truth)
VERSION_NAMES = {
    'kjv': 'King James Version',
    'esv': 'English Standard Version',
    'niv': 'New International Version',
    'nasb': 'New American Standard Bible',
    'nkjv': 'New King James Version',
    'nlt': 'New Living Translation',
    'csb': 'Christian Standard Bible',
    'asv': 'American Standard Version',
    'web': 'World English Bible',
    'bsb': 'Berean Standard Bible',
    'blb': 'Berean Literal Bible',
    'net': 'NET Bible',
    'gnt': 'Good News Translation',
    'cev': 'Contemporary English Version',
    'nrsv': 'New Revised Standard Version',
    'hcsb': 'Holman Christian Standard Bible',
    'amp': 'Amplified Bible',
    'nasb95': 'NASB 1995',
    'nasb77': 'NASB 1977',
    'ylt': "Young's Literal Translation",
    'drb': 'Douay-Rheims Bible',
    'lsv': 'Literal Standard Version',
    'lsb': 'Legacy Standard Bible',
    'msb': 'Majority Standard Bible',
}

# Curated list of inspiring verses for "Verse of the Day"
INSPIRING_VERSES = [
    ("John", 3, 16),
    ("Jeremiah", 29, 11),
    ("Philippians", 4, 13),
    ("Romans", 8, 28),
    ("Proverbs", 3, 5),
    ("Isaiah", 41, 10),
    ("Psalm", 23, 1),
    ("Matthew", 11, 28),
    ("Joshua", 1, 9),
    ("Romans", 12, 2),
    ("Psalm", 46, 1),
    ("Proverbs", 18, 10),
    ("Isaiah", 40, 31),
    ("Philippians", 4, 6),
    ("Psalm", 91, 1),
    ("Matthew", 6, 33),
    ("2 Timothy", 1, 7),
    ("Hebrews", 11, 1),
    ("1 Corinthians", 13, 4),
    ("Galatians", 5, 22),
    ("Ephesians", 2, 8),
    ("James", 1, 5),
    ("1 Peter", 5, 7),
    ("Psalm", 119, 105),
    ("John", 14, 6),
    ("Romans", 5, 8),
    ("Psalm", 37, 4),
    ("Matthew", 5, 14),
    ("John", 8, 32),
    ("Lamentations", 3, 22),
]

@app.route('/api/random-verse', methods=['GET'])
def get_random_verse():
    """Return a random inspiring verse."""
    version = known_version(request.args.get('version')) or DEFAULT_VERSION
    book, chapter, verse = random.choice(INSPIRING_VERSES)
    found = verse_range(version, book, chapter, verse, verse)
    if not found:
        abort(404)
    return jsonify({'reference': f"{book} {chapter}:{verse}", 'text': found[0][1], 'book': book,
                    'chapter': chapter, 'verse': verse, 'version': version.upper()})


def compare_versions(book: str, chapter: int, verse: int, codes, skip=None):
    """The same verse in each translation that has it."""
    rows = []
    for code in codes:
        found = verse_range(code, book, chapter, verse, verse) if code != skip else []
        if found:
            rows.append({'version': code.upper(), 'code': code,
                         'version_name': VERSION_NAMES.get(code, code.upper()), 'text': found[0][1]})
    return rows


@app.route('/api/compare-verse', methods=['GET'])
def compare_verse():
    """Compare the same verse across Bible versions."""
    book = request.args.get('book', '')
    chapter = request.args.get('chapter', type=int)
    verse = request.args.get('verse', type=int)
    if not all([book, chapter, verse]):
        return jsonify({'error': 'Missing book, chapter, or verse parameter'}), 400
    asked = [v.strip().lower() for v in request.args.get('versions', '').split(',') if v.strip()]
    codes = [c for c in BIBLE_INDICES if not asked or c in asked]
    book = normalize_book_name(book)
    return jsonify({'reference': f"{book} {chapter}:{verse}", 'book': book, 'chapter': chapter, 'verse': verse,
                    'comparisons': compare_versions(book, chapter, verse, codes)})


@app.route('/api/versions', methods=['GET'])
def get_versions():
    return jsonify({'versions': available_versions()})


@app.route('/api/bible-index', methods=['GET'])
def get_bible_index():
    """Return the structure of the Bible library."""
    version = known_version(request.args.get('version'))
    if not version:
        abort(404)
    return jsonify({'testaments': BIBLE_INDICES[version], 'version': version, 'versions': list(BIBLE_INDICES)})


@app.route('/api/bible-passage', methods=['GET'])
def get_bible_passage():
    """Return a chapter, given book and chapter (and optional version, start, end) or path=version/book/chapter."""
    book = request.args.get('book', '').strip()
    chapter = _safe_int(request.args.get('chapter'))
    version = request.args.get('version', '')
    parts = request.args.get('path', '').strip().split('/')
    if len(parts) >= 3:
        version, book, chapter = parts[0], parts[1], _safe_int(parts[2])
    if not book or chapter is None:
        return jsonify({'error': 'Provide either a path or both book and chapter parameters.'}), 400

    version, book = known_version(version), normalize_book_name(book)
    verses = chapter_verses(version, book, chapter)
    if not verses:
        return jsonify({'error': 'Bible passage not found'}), 404
    return jsonify({
        'book': book, 'testament': get_testament(book), 'chapter': str(chapter),
        'path': f"{version}/{book}/{chapter}", 'version': version,
        'verses': [{'number': str(n), 'text': text} for n, text in verses],
        'highlight': {'start': _safe_int(request.args.get('start')), 'end': _safe_int(request.args.get('end'))},
    })


@app.route('/api/verse-preview', methods=['GET'])
def get_verse_preview():
    """Return the text of book, chapter, verse_start and optional verse_end, for previews."""
    book = request.args.get('book', '').strip()
    chapter = _safe_int(request.args.get('chapter'))
    start = _safe_int(request.args.get('verse_start'))
    end = _safe_int(request.args.get('verse_end')) or start
    if not book or chapter is None or start is None:
        return jsonify({'error': 'book, chapter, and verse_start are required'}), 400
    version, book = known_version(request.args.get('version')), normalize_book_name(book)
    verses = verse_range(version, book, chapter, start, end)
    if not verses:
        return jsonify({'error': 'Verse not found'}), 404
    return jsonify({'book': book, 'chapter': chapter, 'verse_start': start, 'verse_end': end,
                    'text': ' '.join(f"{n}. {text}" for n, text in verses), 'version': version})


@app.route('/api/health', methods=['GET'])
def health_check():
    """Report whether answers can be written, and how the last AI job went."""
    count = 0
    if rag and rag.collection:
        try:
            count = rag.collection.count()
        except Exception as e:
            print(f"Health check could not count passages: {e}", flush=True)
    return jsonify({'status': 'healthy' if count and BIBLE_INDICES else 'degraded', 'rag_initialized': rag is not None,
                    'passages_count': count, 'last_ai_job': tracing.last_ai_job()})


# ---------------------------------------------------------------------------
# Bible pages
# ---------------------------------------------------------------------------

@app.route('/bible')
def bible_index_default():
    """Serve the Bible index page for the default version."""
    return bible_index(DEFAULT_VERSION)


@app.route('/bible/<version>')
def bible_index(version):
    """Serve the Bible index page showing all books and chapters."""
    code = known_version(version)
    if not code:
        if normalize_book_name(version) in BOOK_ORDER:  # /bible/Genesis
            return redirect(url_for('bible_chapter_legacy', book=normalize_book_name(version), chapter=1))
        abort(404)
    canonical = site_url('bible_index_default') if code == DEFAULT_VERSION else site_url('bible_index', version=code)
    return render_template('bible_index.html', index=BIBLE_INDICES[code], version=code,
                           version_name=VERSION_NAMES.get(code, code.upper()),
                           available_versions=available_versions(), canonical_url=canonical)


def chapter_url(version, book, chapter, make=url_for):
    if version == DEFAULT_VERSION:
        return make('bible_chapter_legacy', book=book, chapter=chapter)
    return make('bible_chapter', version=version, book=book, chapter=chapter)


def _bible_schema(headline, description, edition):
    return {
        "@context": "https://schema.org", "@type": "Article", "headline": headline,
        "description": description, "inLanguage": "en",
        "isPartOf": {"@type": "Book", "name": "The Holy Bible", "bookEdition": edition},
    }


@app.route('/bible/<book>/<chapter>')
def bible_chapter_legacy(book, chapter):
    """Serve a specific Bible chapter in the default version."""
    return bible_chapter(DEFAULT_VERSION, book, chapter)


@app.route('/bible/<version>/<book>/<chapter>')
def bible_chapter(version, book, chapter):
    """Serve a specific Bible chapter."""
    if not known_version(version) and normalize_book_name(version) in BOOK_ORDER:  # /bible/John/3/16
        return redirect(url_for('bible_verse', version=DEFAULT_VERSION, book=normalize_book_name(version),
                                chapter=book, verse=chapter))
    version, book, chapter = known_version(version), normalize_book_name(book), _safe_int(chapter)
    verses = chapter_verses(version, book, chapter) if version and chapter else []
    if not verses:
        abort(404)

    previous, following = get_next_prev_chapters(book, chapter, version)
    name = VERSION_NAMES.get(version, version.upper())
    title = f"{book} {chapter} - {version.upper()} Bible | Athelstan"
    description = f"Read {book} chapter {chapter} in the {name}. {verses[0][1][:100]}..."
    return render_template(
        'passage.html', title=title, description=description,
        canonical_url=chapter_url(version, book, chapter, site_url),
        schema=_bible_schema(f"{book} Chapter {chapter}", description, name),
        passage_title=f"{book} {chapter}", passage_subtitle=name, verses=verses,
        prev_chapter_url=chapter_url(version, *previous) if previous else None,
        next_chapter_url=chapter_url(version, *following) if following else None,
        book=book, chapter=chapter, version=version, available_versions=available_versions())


@app.route('/bible/<version>/<book>/<chapter>/<verse>')
def bible_verse(version, book, chapter, verse):
    """Serve a specific Bible verse with comparisons."""
    version, book = known_version(version), normalize_book_name(book)
    chapter, verse = _safe_int(chapter), _safe_int(verse)
    found = verse_range(version, book, chapter, verse, verse) if version and chapter and verse else []
    if not found:
        abort(404)
    text, name = found[0][1], VERSION_NAMES.get(version, version.upper())
    description = f"Read {book} {chapter}:{verse} in the {name}. {text[:100]}"
    return render_template(
        'verse.html', title=f"{book} {chapter}:{verse} - {name} | Athelstan", description=description,
        canonical_url=site_url('bible_verse', version=version, book=book, chapter=chapter, verse=verse),
        schema=_bible_schema(f"{book} {chapter}:{verse}", description, name),
        book=book, chapter=chapter, verse=verse, verse_text=text, version=version, version_name=name,
        available_versions=available_versions(),
        comparisons=compare_versions(book, chapter, verse, BIBLE_INDICES, skip=version))


# ---------------------------------------------------------------------------
# Topics
# ---------------------------------------------------------------------------

# Common Bible topics for SEO
BIBLE_TOPICS = [
    "Adultery", "Anger", "Anxiety", "Backsliding", "Baptism", "Bereavement", "Bitterness", "Blessing",
    "Career", "Charity", "Children", "Comfort", "Compassion", "Confession", "Courage", "Covetousness",
    "Death", "Debt", "Depression", "Devotion", "Discipline", "Divorce", "Doubt", "Enemies", "Envy",
    "Eternity", "Faith", "Family", "Fasting", "Fear", "Fellowship", "Forgiveness", "Friendship",
    "Generosity", "Giving", "Glory", "Gossip", "Grace", "Gratitude", "Grief", "Guilt", "Happiness",
    "Healing", "Heaven", "Hell", "Holiness", "Honesty", "Hope", "Humility", "Idol", "Integrity",
    "Jealousy", "Joy", "Judgment", "Justice", "Kindness", "Love", "Lust", "Marriage", "Mercy",
    "Money", "Mourning", "Obedience", "Overcoming", "Parenting", "Patience", "Peace", "Persecution",
    "Perseverance", "Pride", "Prayer", "Purpose", "Redemption", "Relationships", "Repentance", "Respect", "Resurrection",
    "Sabbath", "Sacrifice", "Salvation", "Satan", "Scripture", "Self-control", "Sickness", "Sin",
    "Soul", "Strength", "Suffering", "Temptation", "Thanksgiving", "Tithe", "Trials", "Trust",
    "Truth", "Understanding", "Vanity", "Wisdom", "Work", "Worry", "Worship", "Youth"
]

TOPIC_SLUGS = {topic.lower().replace(' ', '-'): topic for topic in BIBLE_TOPICS}
@app.route('/topics')
def topics_index():
    """Serve the topics index page."""
    return render_template('topics_index.html', topics=sorted(BIBLE_TOPICS))


def write_topic(slug: str, name: str, request_id: str):
    """Find a topic's verses and write its overview, whichever are missing, and save them."""
    with request_queue.slot(only_if_idle=True) as waited, tracing.ai_job('topic', waited, request_id):
        passages = database.get_topic_passages(slug)
        if not passages:
            # A bare word like "anger" mostly finds God's anger, not help with one's own.
            passages = rag.retrieve_passages(f'What does the Bible teach us about {name}?', version=DEFAULT_VERSION)
            if not passages:
                raise RuntimeError('no passages found')
            database.save_topic_passages(slug, passages)
        if not database.get_topic_overview(name):
            overview = rag.write_text(rag.overview_prompt(name, passages[:5]), 0.7)
            database.save_topic_overview(name, overview)


@app.route('/topics/<slug>')
def topic_page(slug):
    """Serve a topic page. Only listed topics exist, so a made-up address cannot start AI work."""
    if slug not in TOPIC_SLUGS:
        if slug.lower() in TOPIC_SLUGS:
            return redirect(url_for('topic_page', slug=slug.lower()), 301)
        abort(404)
    name = slug.replace('-', ' ')

    # The page itself never waits for Ollama. Missing parts are written for the next visit.
    passages, overview = database.get_topic_passages(slug), database.get_topic_overview(name)
    if rag and not (passages and overview):
        request_id = g.request_id  # So the log shows which visit started the AI work
        writer.request(f'topic:{slug}', lambda: write_topic(slug, name, request_id))

    page = render_template('topic.html', topic_name=TOPIC_SLUGS[slug], overview=overview, passages=passages,
                           overview_html=Markup(markdown_to_safe_html(overview or '')),
                           version=DEFAULT_VERSION, canonical_url=site_url('topic_page', slug=slug))
    if passages or overview:
        return page
    return page, 503, {'Retry-After': '120'}  # Asks search engines to come back instead of saving an empty page


# ---------------------------------------------------------------------------
# Sitemaps
# ---------------------------------------------------------------------------

def _xml(root: str, item: str, entries) -> Response:
    rows = [f'<?xml version="1.0" encoding="UTF-8"?>\n<{root} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for path, modified in entries:
        date = f'<lastmod>{modified}</lastmod>' if modified else ''
        rows.append(f'  <{item}><loc>{xml_escape(SITE_URL + path)}</loc>{date}</{item}>')
    rows.append(f'</{root}>')
    return Response('\n'.join(rows), mimetype='application/xml')


@app.route('/sitemap.xml')
def sitemap_index():
    return _xml('sitemapindex', 'sitemap',
                [(f'/sitemap_{name}.xml', None) for name in ('main', 'topics', 'questions', 'bible')])


@app.route('/sitemap_main.xml')
def sitemap_main():
    pages = ['/', '/bible', '/topics', '/questions', '/devotional', '/plans', '/prayers', '/how-it-works', '/privacy']
    return _xml('urlset', 'url', [(p, None) for p in pages + [f'/plans/{slug}' for slug in READING_PLANS]])


@app.route('/sitemap_topics.xml')
def sitemap_topics():
    return _xml('urlset', 'url', [(f'/topics/{slug}', None) for slug in TOPIC_SLUGS])


@app.route('/sitemap_questions.xml')
def sitemap_questions():
    shares = database.get_recent_shared_conversations(limit=10000)
    return _xml('urlset', 'url', [(f"/q/{s['id']}", s['created_at'][:10]) for s in shares])


@app.route('/sitemap_bible.xml')
def sitemap_bible():
    codes = [c for c in ('kjv', 'esv', 'niv', 'nlt') if c in BIBLE_INDICES] or list(BIBLE_INDICES)
    return _xml('urlset', 'url', [
        (chapter_url(code, book['name'], chapter['number']), None)
        for code in codes for testament in BIBLE_INDICES[code]
        for book in testament['books'] for chapter in book['chapters']])


# ---------------------------------------------------------------------------
# Community pages
# ---------------------------------------------------------------------------

@app.route('/questions')
@app.route('/questions/page/<int:page>')
def questions_directory(page=1):
    """Serve the paginated directory of shared questions."""
    limit = 24
    page = max(1, page)
    shares, total_count = database.get_shared_conversations_paginated(page=page, limit=limit)
    total_pages = max(1, math.ceil(total_count / limit))
    if page > total_pages:
        return redirect(url_for('questions_directory', page=total_pages))
    return render_template('questions_index.html', shares=shares, page=page,
                           total_pages=total_pages, total_count=total_count)


@app.route('/prayers')
def prayers_wall():
    """Serve the Community Prayer Wall page."""
    return render_template('prayers_wall.html', prayers=database.get_public_prayers(limit=50))


@app.route('/api/prayer-wall', methods=['POST'])
@limited(post_limit)
def add_prayer():
    """Take a request for the wall. It stays private until someone approves it (moderate_prayers.py)."""
    data = json_body()
    prayer = text_field(data, 'request', 'Prayer request', 600)
    title = text_field(data, 'title', 'Title', 80, required=False) or 'Prayer request'
    database.save_public_prayer(title, prayer)
    return jsonify({'success': True, 'care': needs_care(prayer)})


@app.route('/api/prayer/<prayer_id>/pray', methods=['POST'])
@limited(pray_limit)
def increment_prayer(prayer_id):
    """Count one more person praying for a request."""
    count = database.increment_prayer_count(prayer_id)
    if count is None:
        abort(404)
    return jsonify({'success': True, 'pray_count': count})


# ---------------------------------------------------------------------------
# Daily devotional
# ---------------------------------------------------------------------------

def verse_for_day(day: datetime):
    """The day's verse. Uses its own generator so other random picks stay random."""
    return random.Random(day.timetuple().tm_yday).choice(INSPIRING_VERSES)


def write_devotional(date_str: str, reference: str, text: str, request_id: str):
    with request_queue.slot(only_if_idle=True) as waited, tracing.ai_job('devotional', waited, request_id):
        reflection = rag.write_text(rag.devotional_prompt(reference, text), 0.7)
        prayer = rag.write_text(rag.closing_prayer_prompt(reference, text), 0.7)
        database.save_daily_devotional(date_str, reference, text, reflection, prayer)


@app.route('/devotional')
def daily_devotional():
    """Serve the day's verse, with its reflection once that has been written."""
    today = datetime.now()
    date_str = today.strftime('%Y-%m-%d')
    devotional = database.get_daily_devotional(date_str)
    if not devotional:
        book, chapter, verse = verse_for_day(today)
        found = verse_range(DEFAULT_VERSION, book, chapter, verse, verse)
        if not found:
            abort(500)
        reference, text = f"{book} {chapter}:{verse}", found[0][1]
        devotional = {'date_str': date_str, 'verse_ref': reference, 'verse_text': text,
                      'reflection': '', 'prayer': ''}
        if rag:
            request_id = g.request_id
            writer.request(f'devotional:{date_str}', lambda: write_devotional(date_str, reference, text, request_id))

    book, chapter, verse, _ = _PLAN_REF_RE.match(devotional['verse_ref']).groups()
    return render_template(
        'devotional.html', devotional=devotional, today_formatted=today.strftime('%A, %B %d, %Y'),
        verse_url=chapter_url(DEFAULT_VERSION, normalize_book_name(book), chapter) + f'#{verse}',
        reflection_html=Markup(markdown_to_safe_html(devotional['reflection'])),
        prayer_html=Markup(markdown_to_safe_html(devotional['prayer'])))


READING_PLANS = {
    'anxiety': {
        'title': 'Overcoming Anxiety & Fear',
        'description': 'A 5-day reading plan to find peace, courage, and trust in times of worry.',
        'days': [
            {'day': 1, 'ref': 'Psalm 23', 'focus': 'The Shepherd\'s Care'},
            {'day': 2, 'ref': 'Philippians 4:6-7', 'focus': 'Prayer & Peace'},
            {'day': 3, 'ref': 'Matthew 6:25-34', 'focus': 'Do Not Worry'},
            {'day': 4, 'ref': 'Joshua 1:9', 'focus': 'Be Strong & Courageous'},
            {'day': 5, 'ref': 'Isaiah 41:10', 'focus': 'I Will Strengthen You'}
        ]
    },
    'relationships': {
        'title': 'Loving Your Neighbor',
        'description': 'A 5-day reading plan focused on patience, forgiveness, and unconditional love.',
        'days': [
            {'day': 1, 'ref': '1 Corinthians 13:4-7', 'focus': 'What Love Is'},
            {'day': 2, 'ref': 'Ephesians 4:31-32', 'focus': 'Kindness & Forgiveness'},
            {'day': 3, 'ref': 'Luke 6:27-36', 'focus': 'Loving Your Enemies'},
            {'day': 4, 'ref': '1 John 4:7-12', 'focus': 'Love Comes From God'},
            {'day': 5, 'ref': 'Colossians 3:12-14', 'focus': 'Clothed in Love'}
        ]
    },
    'grief': {
        'title': 'Comfort in Mourning & Loss',
        'description': 'A 5-day reading plan for finding hope, consolation, and reassurance in times of grief.',
        'days': [
            {'day': 1, 'ref': 'Psalm 34:18', 'focus': 'Near to the Brokenhearted'},
            {'day': 2, 'ref': 'Revelation 21:3-4', 'focus': 'No More Tears'},
            {'day': 3, 'ref': 'John 11:25-26', 'focus': 'The Resurrection & Life'},
            {'day': 4, 'ref': '2 Corinthians 1:3-4', 'focus': 'God of All Comfort'},
            {'day': 5, 'ref': 'Psalm 147:3', 'focus': 'Heal the Brokenhearted'}
        ]
    },
    'purpose': {
        'title': 'Discovering God\'s Plan',
        'description': 'A 5-day reading plan to find wisdom, guidance, and spiritual direction for your life path.',
        'days': [
            {'day': 1, 'ref': 'Jeremiah 29:11', 'focus': 'Plans for Hope & Future'},
            {'day': 2, 'ref': 'Proverbs 3:5-6', 'focus': 'Trust in the Lord'},
            {'day': 3, 'ref': 'Romans 8:28', 'focus': 'Called According to Purpose'},
            {'day': 4, 'ref': 'Psalm 119:105', 'focus': 'Lamp Unto My Feet'},
            {'day': 5, 'ref': 'Ephesians 2:10', 'focus': 'Created for Good Works'}
        ]
    }
}


@app.route('/plans')
def reading_plans():
    """List available multi-day reading plans."""
    return render_template('reading_plans.html', plans=READING_PLANS)


@app.route('/plans/<slug>')
def reading_plan_detail(slug):
    """Show one reading plan with the text for each day."""
    plan = READING_PLANS.get(slug)
    if not plan:
        abort(404)
    days = []
    for day in plan['days']:
        book, chapter, start, end = _PLAN_REF_RE.match(day['ref']).groups()
        if start:
            verses, more = verse_range(DEFAULT_VERSION, book, int(chapter), int(start), int(end or start)), ''
        else:
            verses, more = chapter_verses(DEFAULT_VERSION, book, int(chapter))[:3], ' ...'
        days.append({**day, 'text': ' '.join(f"[{n}] {text}" for n, text in verses) + more})
    return render_template('reading_plan_detail.html', plan={**plan, 'days': days}, slug=slug)


# ---------------------------------------------------------------------------
# Shared answers
# ---------------------------------------------------------------------------

@app.route('/api/share', methods=['POST'])
@limited(post_limit)
def share_conversation():
    """Publish a recent answer, named by the answer_id from its done event."""
    answer = recent_answers.get(json_body().get('answer_id'))
    if not answer:
        return jsonify({'error': 'This answer is too old to share. Please ask again and share the new answer.'}), 410
    if 'share_id' not in answer:
        answer['share_id'] = database.save_conversation(
            answer['question'], answer['answer'], answer['passages'], answer['mode'])
    return jsonify({'share_id': answer['share_id'], 'share_path': url_for('shared_page', share_id=answer['share_id'])})


@app.route('/api/recent-shares', methods=['GET'])
def get_recent_shares():
    limit = min(max(request.args.get('limit', 10, type=int), 1), 50)
    return jsonify({'shares': database.get_recent_shared_conversations(limit=limit)})


@app.route('/q/<share_id>')
def shared_page(share_id):
    """Render a shared conversation page."""
    data = database.get_conversation(share_id)
    if not data:
        abort(404)
    try:
        passages = json.loads(data['passages'] or '[]')
        passages = [p for p in passages if isinstance(p, dict)] if isinstance(passages, list) else []
    except ValueError:
        passages = []

    question, canonical = data['question'], site_url('shared_page', share_id=share_id)
    short = question if len(question) <= 90 else question[:87] + '...'
    schema = {
        "@context": "https://schema.org", "@type": "QAPage", "url": canonical,
        "mainEntity": {
            "@type": "Question", "name": question, "text": question, "answerCount": 1,
            "acceptedAnswer": {
                "@type": "Answer", "text": data['answer'], "url": canonical, "dateCreated": data['created_at'],
                "author": {"@type": "Organization", "name": "Athelstan"},
            },
        },
    }
    return render_template(
        'share.html', title=short, description=f"Athelstan, an AI Bible study helper, answers: {short}",
        canonical_url=canonical, schema=schema, question=question,
        answer_html=Markup(linkify_bible_references(markdown_to_safe_html(data['answer']))),
        passages=passages, mode=normalize_mode(data['mode']), date=data['created_at'][:10])


def main():
    """Run the application with the Waitress production server."""
    print("=" * 60, flush=True)
    print("Athelstan - Web Application", flush=True)
    print("=" * 60, flush=True)
    if not rag:
        print("\n[!] WARNING: RAG pipeline not initialized!", flush=True)
        print("Please run 'python build_embeddings.py' first to create the vector database.", flush=True)
    print(f"* Open your browser to: http://localhost:{os.getenv('WWAIJD_PORT', '5000')}", flush=True)
    print(f"* Traffic log: {tracing.LOG_DIR / tracing.LOG_NAME}", flush=True)
    print("Press Ctrl+C to stop the server\n", flush=True)

    # Caddy runs on this machine. Without this, Waitress drops X-Forwarded-For and
    # every visitor would look like 127.0.0.1.
    serve(app, host='0.0.0.0', port=int(os.getenv('WWAIJD_PORT', '5000')), threads=12,
          trusted_proxy=os.getenv('WWAIJD_TRUSTED_PROXY', '127.0.0.1'), trusted_proxy_count=1,
          trusted_proxy_headers={'x-forwarded-for', 'x-forwarded-proto'}, clear_untrusted_proxy_headers=True)


if __name__ == '__main__':
    main()
