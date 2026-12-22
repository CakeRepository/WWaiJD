"""Stand-in for the ollama package, so tests and the demo server need no model."""

import time

REPLY = "**Take heart.** You are not alone (John 3:16). Bring it to God in prayer, and to a friend today."
state = {'fail': False, 'delay': 0.0, 'reply': REPLY, 'prompts': [], 'silent': 0, 'suggestions': '', 'suggest_prompts': [], 'embeds': 0, 'done_reason': 'stop'}


class Client:
    def __init__(self, *args, **kwargs):
        pass

    def embed(self, model, input, keep_alive=None):
        if state['fail']:
            raise ConnectionError('secret-internal-detail')
        state['embeds'] += 1
        return {'embeddings': [[0.0, 1.0] for _ in input]}

    def generate(self, model, prompt, stream=False, **options):
        if stream:
            return self._stream(prompt)
        if state['fail'] or state['suggestions'] is None:
            raise ConnectionError('secret-internal-detail')
        state['suggest_prompts'].append(prompt)
        return {'response': state['suggestions']}

    def _stream(self, prompt):
        if state['fail']:
            raise ConnectionError('secret-internal-detail')
        state['prompts'].append(prompt)
        for _ in range(state['silent']):
            time.sleep(0.02)
            yield {'response': '', 'done': False}
        words = state['reply'].split(' ')
        for i, word in enumerate(words):
            time.sleep(state['delay'])
            yield {'response': word + (' ' if i + 1 < len(words) else ''), 'done': False}
        yield {'response': '', 'done': True, 'done_reason': state['done_reason']}
