"""
Run the site with a stand-in AI model, to look at pages without Ollama.

    python tests/demo_server.py        then open http://localhost:5055

It keeps its database and log in a temporary folder.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / 'tests' / 'fakes'), str(ROOT)]
workspace = tempfile.mkdtemp(prefix='wwaijd-demo-')
os.environ.setdefault('WWAIJD_PORT', '5055')
os.environ['WWAIJD_DB'] = str(Path(workspace) / 'demo.db')
os.environ['WWAIJD_LOG_DIR'] = workspace

import app  # noqa: E402
import ollama  # noqa: E402

ollama.state['delay'] = 0.08

if __name__ == '__main__':
    app.main()
