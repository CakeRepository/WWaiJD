"""
Show how often the search finds a well-known passage for a set of questions.

    python measure_search.py            every set (about 3 minutes)
    python measure_search.py fresh      one set: tune, check or fresh
    python measure_search.py --plain    without the model's suggestions

The questions and the passages that count are in tests/search_questions.json. Needs Ollama and chroma_db.
Settings were chosen with "tune" and "check". "fresh" was written afterwards, so it is the fairest score.
"""

import json
import sys
import time
from pathlib import Path

from rag_pipeline import BibleRAG
from verse_search import read_suggestions


def main():
    sets = json.loads((Path(__file__).parent / 'tests' / 'search_questions.json').read_text(encoding='utf-8'))
    wanted = [a for a in sys.argv[1:] if not a.startswith('--')] or list(sets)
    rag = BibleRAG(embed_keep_alive='120s')
    for name in wanted:
        found, seconds = 0, []
        for question, expected in sets[name]:
            started = time.monotonic()
            passages = rag.retrieve_passages(question, version='kjv', suggest='--plain' not in sys.argv)
            seconds.append(time.monotonic() - started)
            known = known_passages(expected)
            hit = any(p['book'] == b and p['chapter'] == c and p['first_verse'] <= end and p['last_verse'] >= start
                      for p in map(with_range, passages) for b, c, start, end in known)
            found += hit
            if not hit:
                print(f"  missed: {question}  got: {', '.join(p['reference'] for p in passages)}")
        print(f'{name}: {found} of {len(sets[name])} found, middle time {sorted(seconds)[len(seconds) // 2]:.1f}s', flush=True)


def known_passages(references):
    return [read_suggestions(r)[1][0] for r in references]


def with_range(passage):
    first, _, last = passage['verses'].partition('-')
    return {**passage, 'first_verse': int(first), 'last_verse': int(last or first)}


if __name__ == '__main__':
    main()
