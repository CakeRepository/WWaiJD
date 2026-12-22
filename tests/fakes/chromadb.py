"""Stand-in for chromadb: always finds the same two passages."""

PASSAGES = [
    ('John', 'New Testament', 3, '16-17', 'For God so loved the world, that he gave his only begotten Son.'),
    ('Psalms', 'Old Testament', 34, '18', 'The LORD is nigh unto them that are of a broken heart.'),
]


class Collection:
    def count(self):
        return 2 * len(PASSAGES)

    def get(self, limit, offset, include):
        rows = [(p, version) for version in ('kjv', 'web') for p in PASSAGES][offset:offset + limit]
        return {
            'documents': [p[4] for p, _ in rows],
            'embeddings': [[0.0, 1.0] if p[0] == 'John' else [0.6, 0.8] for p, _ in rows],
            'metadatas': [{'book': b, 'testament': t, 'chapter': c, 'verses': v, 'version': version}
                          for (b, t, c, v, _), version in rows],
        }


class PersistentClient:
    def __init__(self, path=None):
        pass

    def get_collection(self, name):
        return Collection()
