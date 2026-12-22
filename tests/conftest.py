import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'tests' / 'fakes'), str(ROOT)]
_workspace = Path(tempfile.mkdtemp(prefix='wwaijd-test-'))
os.environ['WWAIJD_DB'] = str(_workspace / 'test.db')
os.environ['WWAIJD_LOG_DIR'] = str(_workspace)

import json_bible_utils  # noqa: E402
import bible_utils  # noqa: E402

# A tiny made-up library, so tests do not need the downloaded Bibles.
LIBRARY = {
    'kjv': {
        'Genesis': {'1': {'1': 'In the beginning', '2': 'And the earth'}},
        'Psalms': {'23': {'1': 'The LORD is my shepherd', '2': 'He maketh me', '3': 'He restoreth', '4': 'Yea'}},
        'John': {'3': {'16': 'For God so loved the world', '17': 'For God sent not <his> Son'}},
        '2 Timothy': {'1': {'7': 'For God hath not given us the spirit of fear'}},
    },
    'web': {'John': {'3': {'16': 'For God so loved the world, WEB'}}},
}

import app as site  # noqa: E402
import background  # noqa: E402
import database  # noqa: E402
import ollama  # noqa: E402
import safety  # noqa: E402

_data = _workspace / 'bible-data'
(_data / 'json').mkdir(parents=True)
for _code, _books in LIBRARY.items():
    (_data / 'json' / f'{_code}.json').write_text(json.dumps(_books), encoding='utf-8')

BROWSER = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0) Chrome/140'}


@pytest.fixture(autouse=True)
def clean_site(monkeypatch):
    monkeypatch.setattr(site, 'BIBLE_DATA_DIR', _data)
    monkeypatch.setattr(site, 'BIBLE_INDICES', {c: bible_utils.build_bible_index(_data, version=c) for c in LIBRARY})
    monkeypatch.setattr(site, 'DEFAULT_VERSION', 'kjv')
    monkeypatch.setattr(site, 'INSPIRING_VERSES', [('2 Timothy', 1, 7)])
    monkeypatch.setattr(site, 'writer', background.BackgroundWriter())
    ollama.state.update(fail=False, delay=0.0, reply=ollama.REPLY, prompts=[], silent=0, embeds=0, done_reason='stop',
                        suggestions='', suggest_prompts=[])
    for name in ('ai_limit', 'search_limit', 'post_limit', 'pray_limit'):
        getattr(site, name)._hits.clear()
    with database.connect() as conn:
        for table in ('shared_conversations', 'stats', 'topic_overviews', 'topic_passages', 'public_prayers', 'daily_devotionals'):
            conn.execute(f'DELETE FROM {table}')
    writer = site.writer
    yield
    # Let background writing finish, so it cannot hold up or change the next test.
    ollama.state['delay'] = 0.0
    deadline = time.monotonic() + 5
    while writer._running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not writer._running


@pytest.fixture
def client():
    test_client = site.app.test_client()
    test_client.environ_base['HTTP_USER_AGENT'] = BROWSER['User-Agent']
    return test_client


@pytest.fixture
def traffic():
    """Return the traffic events written since the test began."""
    path = _workspace / 'traffic.jsonl'
    start = path.stat().st_size if path.exists() else 0

    def read():
        with open(path, encoding='utf-8') as f:
            f.seek(start)
            return [json.loads(line) for line in f]
    return read
