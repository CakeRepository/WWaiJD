"""
Find Bible passages by meaning.

Every translation is searched at once and the results are combined verse by verse, because a question in
today's words often matches a modern translation far better than the King James. The passages returned
are always in the translation the reader chose.

`python measure_search.py` shows how often this finds well-known passages.
"""

import re
from typing import Dict, List, Sequence, Tuple

import numpy as np

QUESTION_LABEL = 'task: search result | query: '
SENTENCE_WEIGHT = 0.5  # for the sentences the model suggests
REFERENCE_BONUS = 2.0  # for a passage the model names, not enough to lift one that does not fit
MAX_JOINED = 3  # neighbouring pieces joined into one passage
PAGE = 4000

_REFERENCE = re.compile(r'((?:[1-3] )?[A-Z][a-z]+(?: of [A-Z][a-z]+)?) (\d+)(?::(\d+)(?:\s*[-\u2013]\s*(\d+))?)?')
_BOOK_ALIASES = {'Psalm': 'Psalms', 'Song of Songs': 'Song of Solomon'}


def read_suggestions(text: str) -> Tuple[List[str], List[Tuple[str, int, int, int]]]:
    """Split the model's lines into sentences to search for and references (book, chapter, start, end)."""
    sentences, references = [], []
    for line in text.splitlines():
        match = _REFERENCE.search(line)
        if match:
            book, chapter, start, end = match.groups()
            start = int(start or 1)
            references.append((_BOOK_ALIASES.get(book, book), int(chapter), start, int(end or start)))
        elif line.strip(' .-"*0123456789'):
            sentences.append(line.strip(' .-"*0123456789'))
    return sentences[:3], references[:4]


def verse_span(label: str, text: str) -> Tuple[int, int]:
    """
    Return the first and last verse really in a stored passage.

    build_embeddings.py labels most passages one verse too long, so the numbers in the text decide.
    """
    first, _, last = str(label).partition('-')
    first, last = int(first), int(last or first)
    present = [n for n in map(int, re.findall(r'(?:^| )(\d+)\. ', text)) if first <= n <= last]
    return first, max(present) if present else last


def _standardise(scores: np.ndarray) -> np.ndarray:
    spread = scores.std()
    return (scores - scores.mean()) / spread if spread else scores * 0


def _adjacent(a: Dict, b: Dict) -> bool:
    return (a['book'], a['chapter']) == (b['book'], b['chapter']) and (
        a['last'] + 1 == b['first'] or b['last'] + 1 == a['first'])


class _Translation:
    def __init__(self, vectors, passages, verse_lists):
        self.vectors, self.passages, self.verse_lists = vectors, passages, verse_lists
        self.flat = np.concatenate(verse_lists)
        self.lengths = np.array([len(v) for v in verse_lists])
        self.starts = np.concatenate([[0], np.cumsum(self.lengths)[:-1]])
        self.owner = np.repeat(np.arange(len(verse_lists)), self.lengths)


class VerseSearch:
    """Holds every passage vector in memory (about 300 MB for nine translations)."""

    def __init__(self, collection):
        self.verse_ids: Dict[Tuple[str, int, int], int] = {}
        self.translations = {}
        loaded = {}
        for offset in range(0, collection.count(), PAGE):
            page = collection.get(limit=PAGE, offset=offset, include=['documents', 'metadatas', 'embeddings'])
            for text, meta, vector in zip(page['documents'], page['metadatas'], page['embeddings']):
                first, last = verse_span(meta['verses'], text)
                book, chapter = meta['book'], int(meta['chapter'])
                verses = f'{first}-{last}' if last > first else str(first)
                passage = {'text': text, 'reference': f'{book} {chapter}:{verses}', 'book': book,
                           'testament': meta['testament'], 'chapter': chapter, 'verses': verses,
                           'source_path': meta.get('source_path'), 'version': meta.get('version', 'kjv'),
                           'first': first, 'last': last}
                ids = np.array([self.verse_ids.setdefault((book, chapter, n), len(self.verse_ids))
                                for n in range(first, last + 1)])
                rows = loaded.setdefault(passage['version'], ([], [], []))
                for row, value in zip(rows, (np.asarray(vector, dtype=np.float32), passage, ids)):
                    row.append(value)
        for version, (vectors, passages, ids) in loaded.items():
            self.translations[version] = _Translation(np.stack(vectors), passages, ids)
        # Some translations leave out a few verses, so each verse is averaged over those that have it.
        self.coverage = np.zeros(len(self.verse_ids), dtype=np.float32)
        for t in self.translations.values():
            self.coverage[np.unique(t.flat)] += 1

    def _scores(self, vector: Sequence[float], target: _Translation) -> np.ndarray:
        """How well each passage of the target translation fits, judged by all translations."""
        vector = np.asarray(vector, dtype=np.float32)
        total = np.zeros(len(self.verse_ids), dtype=np.float32)
        for t in self.translations.values():
            best = np.full(len(total), -np.inf, dtype=np.float32)
            np.maximum.at(best, t.flat, (t.vectors @ vector)[t.owner])
            total += np.where(np.isfinite(best), best, 0)
        verses = total / self.coverage
        return np.add.reduceat(verses[target.flat], target.starts) / target.lengths

    def find(self, question_vectors, version: str, count: int, sentence_vectors=(), references=()) -> List[Dict]:
        """Return up to `count` passages, best first."""
        target = self.translations.get(version)
        if not target:
            return []
        scores = np.mean([_standardise(self._scores(v, target)) for v in question_vectors], axis=0)
        if len(sentence_vectors):
            suggested = np.mean([self._scores(v, target) for v in sentence_vectors], axis=0)
            scores = scores + SENTENCE_WEIGHT * _standardise(suggested)
        named = {self.verse_ids.get((book, chapter, n))
                 for book, chapter, start, end in references for n in range(start, min(end, start + 200) + 1)}
        named.discard(None)
        if named:
            hits = np.isin(target.flat, list(named))
            scores = scores + REFERENCE_BONUS * (np.add.reduceat(hits.astype(int), target.starts) > 0)
        return self._join(target.passages, scores, count)

    @staticmethod
    def _join(passages, scores, count: int) -> List[Dict]:
        """Take the best pieces, joining neighbours so one chapter does not use up every place."""
        groups: List[List[int]] = []
        for i in np.argsort(-scores)[:count * MAX_JOINED]:
            i = int(i)
            near = next((g for g in groups if any(_adjacent(passages[i], passages[j]) for j in g)), None)
            if near is not None:
                if len(near) < MAX_JOINED:
                    near.append(i)
            elif len(groups) < count:
                groups.append([i])
        found = []
        top = [float(scores[g[0]]) for g in groups]
        for group, score in zip(groups, top):
            pieces = sorted((passages[i] for i in group), key=lambda p: p['first'])
            first, last = pieces[0]['first'], pieces[-1]['last']
            verses = f'{first}-{last}' if last > first else str(first)
            spread = top[0] - top[-1]
            passage = {k: v for k, v in pieces[0].items() if k not in ('first', 'last')}
            passage.update(text=' '.join(p['text'] for p in pieces), verses=verses,
                           reference=f"{passage['book']} {passage['chapter']}:{verses}",
                           relevance=round(100 * (score - top[-1]) / spread, 1) if spread else 100.0)
            found.append(passage)
        return found
