"""Stand-in for chromadb: always finds the same two passages."""

PASSAGES = [
    ('John', 'New Testament', 3, '16-17', 'For God so loved the world, that he gave his only begotten Son.'),
    ('Psalms', 'Old Testament', 34, '18', 'The LORD is nigh unto them that are of a broken heart.'),
]


class Collection:
    def count(self):
        return len(PASSAGES)

    def query(self, query_embeddings, n_results, where=None):
        return {
            'documents': [[p[4] for p in PASSAGES]],
            'distances': [[0.2, 0.4]],
            'metadatas': [[{'reference': f'{b} {c}:{v}', 'book': b, 'testament': t, 'chapter': c, 'verses': v,
                            'version': (where or {}).get('version', 'kjv')} for b, t, c, v, _ in PASSAGES]],
        }


class PersistentClient:
    def __init__(self, path=None):
        pass

    def get_collection(self, name):
        return Collection()
