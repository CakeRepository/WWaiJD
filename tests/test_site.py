import json
import re
import threading
import time

import pytest

import app as site
import database
import ollama
import queue_manager
import safety
import tracing


def events(response):
    return [(e, json.loads(d)) for e, d in re.findall(r'event: (\w+)\ndata: (.+)\n\n', response.get_data(as_text=True))]


def ask(client, question='How do I find hope?', **extra):
    return events(client.post('/api/ask-stream', json={'question': question, **extra}))


def wait_for(check, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


# ---- Pages ----

@pytest.mark.parametrize('path', [
    '/', '/?q=hope', '/bible', '/bible/web', '/bible/John/3', '/bible/kjv/John/3', '/bible/web/John/3',
    '/bible/kjv/John/3/16', '/topics', '/questions',
    '/prayers', '/plans', '/plans/anxiety', '/plans/grief', '/devotional', '/privacy', '/how-it-works',
    '/robots.txt', '/llms.txt', '/sitemap.xml', '/sitemap_main.xml', '/sitemap_topics.xml', '/sitemap_questions.xml',
    '/sitemap_bible.xml', '/api/health', '/api/stats', '/api/versions', '/api/random-verse', '/api/recent-shares',
])
def test_page_loads(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert 'Content-Security-Policy' in response.headers
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', response.get_data(as_text=True), re.S):
        json.loads(block)


@pytest.mark.parametrize('path', [
    '/nope', '/topics/null', '/topics/toggletheme()', '/bible/klingon', '/bible/John/99', '/bible/kjv/John/x',
    '/bible/kjv/John/3/99', '/bible/..%5C..%5Csecret/John/3', '/q/missing', '/plans/nope',
])
def test_missing_pages_are_readable_404s(client, path):
    response = client.get(path)
    assert response.status_code == 404
    assert '<h1>Page not found</h1>' in response.get_data(as_text=True)


def test_api_404_is_json(client):
    assert client.get('/api/nope').get_json() == {'error': 'Page not found'}


@pytest.mark.parametrize('old, new', [
    ('/bible/Genesis', '/bible/Genesis/1'), ('/bible/John/3/16', '/bible/kjv/John/3/16'), ('/topics/Hope', '/topics/hope'),
    ('/static/passage.html?book=John&chapter=3', '/bible/John/3'), ('/static/bible.html', '/bible'),
    ('/static/passage.html?path=web/John/3', '/bible/web/John/3'),
    ('/static/how-it-works.html', '/how-it-works'),
])
def test_old_addresses_redirect(client, old, new):
    response = client.get(old)
    assert response.status_code in (301, 302) and response.location == new


def test_verse_text_is_escaped(client):
    assert 'not &lt;his&gt; Son' in client.get('/bible/John/3').get_data(as_text=True)


def test_plan_reads_ranges_and_whole_chapters(client):
    page = client.get('/plans/anxiety').get_data(as_text=True)
    assert '[1] The LORD is my shepherd [2] He maketh me [3] He restoreth ...' in page


def test_compare_verse_finds_every_translation(client):
    found = client.get('/api/compare-verse?book=john&chapter=3&verse=16').get_json()
    assert [c['version'] for c in found['comparisons']] == ['KJV', 'WEB']


@pytest.mark.parametrize('slug', ['hope', 'self-control', 'relationships'])
def test_topic_page_gathers_its_verses_for_the_next_visit(client, slug):
    first = client.get(f'/topics/{slug}')
    assert first.status_code == 503 and 'being gathered' in first.get_data(as_text=True)
    assert wait_for(lambda: database.get_topic_overview(slug.replace('-', ' ')))
    ollama.state['embeds'] = 0
    second = client.get(f'/topics/{slug}')
    assert second.status_code == 200 and '/bible/kjv/John/3#16"' in second.get_data(as_text=True)
    assert ollama.state['embeds'] == 0
    json.loads(re.search(r'ld\+json">(.*?)</script>', second.get_data(as_text=True), re.S).group(1))


def test_canonical_links_use_the_public_address(client):
    assert '<link rel="canonical" href="https://wwaijd.org/topics/hope">' in client.get('/topics/hope').get_data(as_text=True)


# ---- Asking ----

def test_answer_streams_and_can_be_shared_once(client):
    answer = ask(client)
    assert [e for e, _ in answer if e != 'chunk'] == ['passages', 'done']
    assert ''.join(d['text'] for e, d in answer if e == 'chunk') == ollama.REPLY
    answer_id = answer[-1][1]['answer_id']
    first = client.post('/api/share', json={'answer_id': answer_id}).get_json()
    again = client.post('/api/share', json={'answer_id': answer_id}).get_json()
    assert first == again
    page = client.get(first['share_path']).get_data(as_text=True)
    assert '<strong>Take heart.</strong>' in page
    assert '<a href="/bible/kjv/John/3#16" class="bible-ref-link">John 3:16</a>' in page


@pytest.mark.parametrize('body', [
    {}, {'question': 'Q', 'answer': '<script>alert(1)</script>'}, {'answer_id': 'guess'}, {'answer_id': ['x']}, {'answer_id': None},
])
def test_nobody_can_publish_their_own_text(client, body):
    assert client.post('/api/share', json=body).status_code == 410
    assert database.get_recent_shared_conversations() == []


def test_old_shared_rows_cannot_run_scripts(client):
    bad = '</script><script>alert(1)</script><img src=x onerror=alert(1)>[x](javascript:alert(1)) See John 3:16'
    share = database.save_conversation('"Quote"\n' + bad, bad, [{'book': '"><script>', 'chapter': 1, 'text': bad}], bad)
    page = client.get(f'/q/{share}').get_data(as_text=True)
    assert 'alert(1)</script>' not in page and '<img' not in page.split('<main')[1] and 'javascript:' not in page.split('<main')[1].split('</article>')[1]
    schema = json.loads(re.search(r'ld\+json">(.*?)</script>', page, re.S).group(1))
    assert schema['mainEntity']['name'].startswith('"Quote"\n')


@pytest.mark.parametrize('body', [
    None, [], {'question': 5}, {'question': '  '}, {'question': 'x' * 2001}, {'question': 'hi', 'version': '../../x'},
])
@pytest.mark.parametrize('path', ['/api/ask', '/api/ask-stream'])
def test_bad_questions_get_a_clear_400(client, path, body):
    response = client.post(path, json=body)
    assert response.status_code == 400 and response.get_json()['error']


@pytest.mark.parametrize('path, body', [
    ('ask', {'question': 'hope'}), ('study', {'topic': 'hope'}), ('prayer', {'request': 'hope'}), ('parable', {'topic': 'hope'}),
])
def test_every_tool_answers_and_hides_internal_errors(client, path, body, traffic):
    assert client.post(f'/api/{path}', json=body).status_code == 200
    assert events(client.post(f'/api/{path}-stream', json=body))[-1][0] == 'done'
    ollama.state['fail'] = True
    plain = client.post(f'/api/{path}', json=body)
    streamed = client.post(f'/api/{path}-stream', json=body)
    assert plain.status_code == 502 and events(streamed)[-1][0] == 'error'
    assert 'secret-internal-detail' not in plain.get_data(as_text=True) + streamed.get_data(as_text=True)
    assert [e['ok'] for e in traffic() if e['event'] == 'ai'] == [True, True, False, False]


def test_empty_model_reply_is_an_error(client):
    ollama.state['reply'] = ''
    assert ask(client)[-1][0] == 'error'


def test_quiz_accepts_only_complete_questions(client):
    ollama.state['reply'] = '```json\n{"question": "Q", "options": ["a","b","c","d"], "correct_index": 2}\n```'
    assert client.post('/api/quiz', json={}).get_json()['correct_index'] == 2
    ollama.state['reply'] = '{"question": "Q", "options": ["a"], "correct_index": 9}'
    assert client.post('/api/quiz', json={}).status_code == 502


@pytest.mark.parametrize('text, expected', [
    ('I want to kill myself', True), ('I don’t want to live anymore', True), ('my husband hits me', True),
    ('What does the Bible say about death?', False), ('Why did Cain kill Abel?', False), ('How do I end my day in prayer?', False),
])
def test_care_note_for_people_in_danger(client, text, expected):
    assert safety.needs_care(text) is expected
    assert (ask(client, text)[0][0] == 'care') is expected


# ---- Limits and the queue ----

def test_flood_from_one_visitor_is_limited_but_others_are_not(client):
    codes = [client.post('/api/share', json={}, environ_base={'REMOTE_ADDR': '8.8.8.8'}).status_code for _ in range(11)]
    assert codes == [410] * 10 + [429]
    assert client.post('/api/share', json={}, environ_base={'REMOTE_ADDR': '8.8.4.4'}).status_code == 410


def test_local_addresses_are_never_locked_out(client):
    assert {client.post('/api/share', json={}).status_code for _ in range(15)} == {410}


def test_limiter_window_passes():
    now = [0.0]
    limiter = safety.RateLimiter(1, 10, clock=lambda: now[0])
    assert limiter.retry_after('a') == 0 and limiter.retry_after('a') > 0
    now[0] = 10.1
    assert limiter.retry_after('a') == 0
    now[0] = 30
    limiter.retry_after('b')
    assert list(limiter._hits) == ['b']


def test_queue_is_bounded_ordered_and_times_out():
    queue = queue_manager.RequestQueue(max_waiting=2, max_wait=0.05)
    first = queue.join()
    assert queue.is_turn(first)
    second, third = queue.join(), queue.join()
    with pytest.raises(queue_manager.QueueFull):
        queue.join()
    assert not queue.is_turn(third)
    with pytest.raises(queue_manager.QueueTimeout):
        list(queue.wait_updates(second, interval=0.01))
    queue.leave(second)
    queue.leave(first)
    assert queue.is_turn(third)


def test_busy_site_says_so(client, monkeypatch):
    monkeypatch.setattr(site, 'request_queue', queue_manager.RequestQueue(max_waiting=0))
    assert ask(client) == [('error', {'error': site.AI_BUSY})]
    assert client.post('/api/ask', json={'question': 'x'}).status_code == 503


def test_topic_crawl_leaves_the_line_open_for_people(client):
    ollama.state['delay'] = 0.02
    for slug in list(site.TOPIC_SLUGS)[:12]:
        client.get(f'/topics/{slug}')
    assert len(site.request_queue._queue) == 0
    ollama.state['delay'] = 0
    assert ask(client)[-1][0] == 'done'


def test_one_visitor_cannot_fill_the_line():
    queue = queue_manager.RequestQueue()
    mine = [queue.join('8.8.8.8'), queue.join('8.8.8.8')]
    with pytest.raises(queue_manager.QueueFull):
        queue.join('8.8.8.8')
    queue.join('8.8.4.4')
    with pytest.raises(queue_manager.QueueFull):
        queue.join(only_if_idle=True)
    queue.leave(mine[0])
    queue.join('8.8.8.8')


def test_silent_model_sends_heartbeats(client):
    ollama.state['silent'] = 3
    body = client.post('/api/ask-stream', json={'question': 'hope'}).get_data(as_text=True)
    assert body.count(': waiting\n\n') >= 3 and 'event: done' in body


def test_answer_cut_off_by_the_limit_is_not_called_finished(client):
    ollama.state['done_reason'] = 'length'
    assert ask(client)[-1][0] == 'error'


def test_answers_are_forgotten_on_time():
    answers = site.RecentAnswers(max_age=0.1)
    key = answers.add(question='private')
    assert answers.get(key)
    assert wait_for(lambda: not answers._items, 2)


def test_leaving_early_frees_the_queue(client, traffic):
    response = client.post('/api/ask-stream', json={'question': 'hope'}, buffered=False)
    chunks = response.iter_encoded()
    next(chunks), next(chunks)
    response.close()
    assert ask(client)[-1][0] == 'done'
    assert [e.get('error') for e in traffic() if e['event'] == 'ai'] == ['visitor left', None]


# ---- Topics and the devotional ----

def test_topic_overview_is_written_once_in_the_background(client):
    ollama.state['delay'] = 0.01
    for _ in range(5):
        client.get('/topics/hope')
    assert wait_for(lambda: database.get_topic_overview('hope'))
    assert len(ollama.state['prompts']) == 1
    assert '<strong>Take heart.</strong>' in client.get('/topics/hope').get_data(as_text=True)


def test_devotional_never_waits_for_the_model(client):
    ollama.state['delay'] = 0.02
    started = time.monotonic()
    page = client.get('/devotional').get_data(as_text=True)
    assert time.monotonic() - started < 0.3
    assert 'still being written' in page and 'href="/bible/2%20Timothy/1#7"' in page
    today = site.datetime.now().strftime('%Y-%m-%d')
    assert wait_for(lambda: database.get_daily_devotional(today))
    assert '<strong>Take heart.</strong>' in client.get('/devotional').get_data(as_text=True)


def test_failed_background_job_waits_before_retrying():
    now, calls = [0.0], []
    writer = site.BackgroundWriter(retry_after=100, clock=lambda: now[0])

    def fail():
        calls.append(1)
        raise RuntimeError('down')
    assert writer.request('x', fail) and wait_for(lambda: writer._not_before and not writer._running)
    assert not writer.request('x', fail)
    now[0] = 101
    assert writer.request('x', fail) and wait_for(lambda: len(calls) == 2)


def test_daily_verse_does_not_fix_other_random_choices():
    site.verse_for_day(site.datetime(2026, 1, 1))
    a = site.random.random()
    site.verse_for_day(site.datetime(2026, 1, 1))
    assert site.random.random() != a


# ---- Prayer wall ----

def test_prayers_wait_for_review(client):
    assert client.post('/api/prayer-wall', json={'request': 'Please pray <b>for me</b>'}).get_json()['success']
    prayer = database.get_pending_prayers()[0]
    assert 'Please pray' not in client.get('/prayers').get_data(as_text=True)
    assert client.post(f"/api/prayer/{prayer['id']}/pray").status_code == 404
    assert database.approve_prayer(prayer['id'])
    assert 'Please pray &lt;b&gt;for me&lt;/b&gt;' in client.get('/prayers').get_data(as_text=True)
    assert client.post(f"/api/prayer/{prayer['id']}/pray").get_json()['pray_count'] == 1
    assert database.delete_prayer(prayer['id']) and not database.delete_prayer(prayer['id'])


def test_prayers_from_before_review_stay_on_the_wall(tmp_path, monkeypatch):
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'old.db')
    with database.connect() as conn:
        conn.execute('CREATE TABLE public_prayers (id TEXT PRIMARY KEY, title TEXT, request TEXT NOT NULL, '
                     'pray_count INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)')
        conn.execute("INSERT INTO public_prayers (id, title, request) VALUES ('a', 't', 'old one')")
    database.init_db()
    database.init_db()
    assert [p['request'] for p in database.get_public_prayers()] == ['old one']


# ---- Tracing ----

def test_log_links_ai_work_to_its_request_without_private_words(client, traffic):
    response = client.post('/api/ask-stream?q=secretquery', json={'question': 'my secretquestion'},
                           headers={'Referer': 'https://example.com/secretpath'}, environ_base={'REMOTE_ADDR': '8.8.8.8'})
    response.get_data()
    response.close()
    log = traffic()
    code = response.headers['X-Request-ID']
    assert [e['event'] for e in log if e['id'] == code] == ['ai', 'request']
    request = log[-1]
    assert request['path'] == '/api/ask-stream' and request['status'] == 200 and request['referrer'] == 'example.com'
    text = json.dumps(log)
    assert 'secret' not in text and '8.8.8.8' not in text


@pytest.mark.parametrize('agent, expected', [
    ('Mozilla/5.0 (Windows NT 10.0) Chrome/140', 'browser'), ('Mozilla/5.0 (compatible; bingbot/2.0)', 'bingbot'),
    ('python-requests/2.3', 'bot'), ('', 'bot'), ('Mozilla/5.0 (compatible; SomethingBot/1.0)', 'bot'),
])
def test_agents(agent, expected):
    assert tracing.classify_agent(agent) == expected


def test_only_browsers_count_as_visits(client):
    client.get('/')
    client.get('/', headers={'User-Agent': 'Googlebot/2.1'})
    assert client.get('/api/stats').get_json() == {'visits': 1}


@pytest.mark.parametrize('path, kind', [('/devotional', 'devotional'), ('/topics/hope', 'topic')])
def test_background_ai_work_names_the_visit_that_started_it(client, traffic, capsys, path, kind):
    import traffic_report
    with client.get(path, headers={'User-Agent': 'bingbot/2.0'}) as response:
        code = response.headers['X-Request-ID']
    assert wait_for(lambda: any(e['event'] == 'ai' for e in traffic()))
    job = next(e for e in traffic() if e['event'] == 'ai')
    assert (job['id'], job['kind'], job['ok']) == (code, kind, True)
    traffic_report.main(['--ai'])
    assert f'<- GET {path} by bingbot' in capsys.readouterr().out


def test_traffic_report_runs(client, capsys):
    import traffic_report
    ask(client)
    assert traffic_report.main([]) == 0 and traffic_report.main(['--ai']) == 0
    assert '<- POST /api/ask-stream by browser' in capsys.readouterr().out


def test_unwritable_log_does_not_break_pages(client, monkeypatch):
    def broken(*args):
        raise OSError('disk full')
    monkeypatch.setattr(tracing._logger, 'info', broken)
    assert client.get('/privacy').status_code == 200


# ---- References ----

@pytest.mark.parametrize('text, link', [
    ('In John 3:16 we', 'In <a href="/bible/kjv/John/3#16" class="bible-ref-link">John 3:16</a> we'),
    ('1 John 4:7-12', '<a href="/bible/kjv/1%20John/4#7" class="bible-ref-link">1 John 4:7-12</a>'),
    ('Psalm 23:1', '<a href="/bible/kjv/Psalms/23#1" class="bible-ref-link">Psalm 23:1</a>'),
    ('Meet Bob 3:16 at 5:30', 'Meet Bob 3:16 at 5:30'),
])
def test_reference_links(text, link):
    assert site.linkify_bible_references(text) == link


# ---- The real server, behind a proxy like Caddy ----

def test_waitress_passes_the_visitor_address(monkeypatch):
    import http.client
    seen, holder = [], {}
    monkeypatch.setattr(site.tracing, 'classify_agent', lambda ua: seen.append(site.request.remote_addr) or 'browser')
    import waitress

    def capture(application, **options):
        options.update(host='127.0.0.1', port=0)
        holder['server'] = waitress.create_server(application, **options)
        holder['server'].run()
    monkeypatch.setattr(site, 'serve', capture)
    threading.Thread(target=site.main, daemon=True).start()
    assert wait_for(lambda: 'server' in holder)
    connection = http.client.HTTPConnection('127.0.0.1', holder['server'].effective_port, timeout=5)
    connection.request('GET', '/privacy', headers={'X-Forwarded-For': '203.0.113.9', 'X-Forwarded-Proto': 'https'})
    assert connection.getresponse().status == 200
    holder['server'].close()
    assert seen == ['203.0.113.9']
