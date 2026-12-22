"""Verse search: combining translations, true verse labels, suggestions and joined passages."""

import json
from pathlib import Path

import ollama
import pytest

import app as site
from verse_search import VerseSearch, read_suggestions, verse_span


class Store:
    """rows: (version, book, chapter, label, text, vector)"""

    def __init__(self, rows):
        self.rows = rows

    def count(self):
        return len(self.rows)

    def get(self, limit, offset, include):
        rows = self.rows[offset:offset + limit]
        return {'documents': [r[4] for r in rows], 'embeddings': [r[5] for r in rows],
                'metadatas': [{'version': r[0], 'book': r[1], 'chapter': r[2], 'verses': r[3],
                               'testament': 'New Testament'} for r in rows]}


def library():
    # The King James wording does not match the question [1, 0], but the modern wording of Matthew does.
    return Store([
        ('kjv', 'Matthew', 6, '25-27', '25. Take no thought 26. Behold the fowls', [0.0, 1.0]),
        ('kjv', 'Matthew', 6, '27-28', '27. Which of you 28. And why take ye thought', [0.0, 1.0]),
        ('kjv', 'Job', 9, '34-35', '34. Let him take his rod 35. Then would I speak', [0.5, 0.5]),
        ('kjv', 'Job', 10, '1', '1. My soul is weary', [0.1, 0.1]),
        ('web', 'Matthew', 6, '25-28', "25. Don't be anxious 26. See the birds 27. Which 28. Why", [1.0, 0.0]),
        ('web', 'Job', 9, '34-35', '34. Let him take 35. Then I would speak', [0.1, 0.9]),
        ('web', 'Job', 10, '1', '1. My soul is weary', [0.0, 0.1]),
    ])


@pytest.mark.parametrize('label, text, span', [
    ('1-6', '1. a 2. b 3. c 4. d 5. e', (1, 5)),
    ('6', '6. a', (6, 6)),
    ('16-17', 'no numbers here', (16, 17)),
    ('3-5', '3. he had 40. men 4. and', (3, 4)),
])
def test_label_covers_only_the_verses_in_the_text(label, text, span):
    assert verse_span(label, text) == span


def test_a_modern_translation_helps_find_the_king_james_passage():
    best = VerseSearch(library()).find([[1.0, 0.0]], 'kjv', 2)[0]
    assert best['reference'] == 'Matthew 6:25-28' and best['version'] == 'kjv'
    assert best['text'].startswith('25. Take no thought') and best['text'].endswith('take ye thought')
    assert best['relevance'] == 100.0


def test_chapters_are_not_joined_together():
    found = VerseSearch(library()).find([[1.0, 0.0]], 'kjv', 5)
    assert sorted(p['reference'] for p in found) == ['Job 10:1', 'Job 9:34-35', 'Matthew 6:25-28']


def test_unknown_translation_finds_nothing():
    assert VerseSearch(library()).find([[1.0, 0.0]], 'xyz', 5) == []


def test_named_passage_moves_up_and_made_up_ones_are_ignored():
    search = VerseSearch(library())
    named = search.find([[1.0, 0.0]], 'kjv', 3, references=[('Job', 10, 1, 1), ('Job', 99, 1, 3), ('Hezekiah', 1, 1, 1)])
    assert [p['reference'] for p in named].index('Job 10:1') < 2


def test_reading_the_models_lines():
    sentences, references = read_suggestions(
        '1. Rest in God.\n\nHe gives strength.\nMatthew 11:28\u201330.\n- Psalm 23\n1 John 4:7')
    assert sentences == ['Rest in God', 'He gives strength']
    assert references == [('Matthew', 11, 28, 30), ('Psalms', 23, 1, 1), ('1 John', 4, 7, 7)]
    assert read_suggestions('') == ([], [])


def test_search_still_works_when_suggestions_fail():
    ollama.state['suggestions'] = None
    assert site.rag.retrieve_passages('worry', version='kjv')[0]['reference'] == 'John 3:16-17'


def test_plain_search_does_not_ask_the_model(client):
    assert client.post('/api/search', json={'query': 'hope'}).get_json()['count'] == 2
    assert ollama.state['suggest_prompts'] == []


def test_a_question_asks_the_model_for_suggestions(client):
    client.post('/api/ask', json={'question': 'I feel alone'})
    assert len(ollama.state['suggest_prompts']) == 1 and 'I feel alone' in ollama.state['suggest_prompts'][0]


def test_every_measured_passage_can_be_read():
    sets = json.loads((Path(__file__).parent / 'search_questions.json').read_text(encoding='utf-8'))
    for questions in sets.values():
        for question, expected in questions:
            assert question and all(read_suggestions(r)[1] for r in expected)
