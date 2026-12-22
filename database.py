import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Optional, Dict, Union, Any, List, Tuple

DB_PATH = Path(os.getenv('WWAIJD_DB', 'wwaijd.db'))


@contextmanager
def connect():
    """Open the database, commit on success, roll back on error, and always close it."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    """
    Initialize the SQLite database with the shared_conversations and stats tables.

    Creates the tables if they do not already exist.
    """
    with connect() as conn:
        c = conn.cursor()
        c.execute('''
            CREATE TABLE IF NOT EXISTS shared_conversations (
                id TEXT PRIMARY KEY,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                passages TEXT,
                mode TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Create stats table for general tracking
        c.execute('''
            CREATE TABLE IF NOT EXISTS stats (
                key TEXT PRIMARY KEY,
                value INTEGER DEFAULT 0
            )
        ''')

        # Create topic_overviews table for caching LLM topic summaries
        c.execute('''
            CREATE TABLE IF NOT EXISTS topic_overviews (
                topic TEXT PRIMARY KEY,
                summary TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # The verses found for each topic, so topic pages never wait for Ollama
        c.execute('''
            CREATE TABLE IF NOT EXISTS topic_passages (
                slug TEXT PRIMARY KEY,
                passages TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Create public_prayers table for the community prayer wall
        c.execute('''
            CREATE TABLE IF NOT EXISTS public_prayers (
                id TEXT PRIMARY KEY,
                title TEXT,
                request TEXT NOT NULL,
                pray_count INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                approved INTEGER NOT NULL DEFAULT 1
            )
        ''')
        # Prayers already on the wall when review was added stay there; new ones are saved with approved = 0.
        columns = [row['name'] for row in c.execute('PRAGMA table_info(public_prayers)')]
        if 'approved' not in columns:
            c.execute('ALTER TABLE public_prayers ADD COLUMN approved INTEGER NOT NULL DEFAULT 1')

        # Create daily_devotionals table to cache LLM generated reflections daily
        c.execute('''
            CREATE TABLE IF NOT EXISTS daily_devotionals (
                date_str TEXT PRIMARY KEY,
                verse_ref TEXT NOT NULL,
                verse_text TEXT NOT NULL,
                reflection TEXT NOT NULL,
                prayer TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')


def get_topic_overview(topic: str) -> Optional[str]:
    """Retrieve cached topic summary."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('SELECT summary FROM topic_overviews WHERE topic = ?', (topic.lower(),))
        row = c.fetchone()
        return row[0] if row else None


def save_topic_overview(topic: str, summary: str):
    """Cache topic summary."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT OR REPLACE INTO topic_overviews (topic, summary)
            VALUES (?, ?)
        ''', (topic.lower(), summary))


def get_topic_passages(slug: str) -> List[Dict[str, Any]]:
    """Return the verses saved for a topic, or an empty list."""
    with connect() as conn:
        row = conn.execute('SELECT passages FROM topic_passages WHERE slug = ?', (slug,)).fetchone()
        return json.loads(row[0]) if row else []


def save_topic_passages(slug: str, passages: List[Dict[str, Any]]):
    """Remember the verses found for a topic. Delete the rows after rebuilding the embeddings."""
    with connect() as conn:
        conn.execute('INSERT OR REPLACE INTO topic_passages (slug, passages) VALUES (?, ?)', (slug, json.dumps(passages)))


def save_conversation(
    question: str,
    answer: str,
    passages: Union[List[Dict[str, Any]], str],
    mode: str = 'balanced'
) -> str:
    """
    Save a conversation to the database and return its unique ID.

    Args:
        question: The user's question.
        answer: The AI generated answer.
        passages: The list of Bible passages used, or a JSON string of them.
        mode: The tone/mode used for the answer. Defaults to 'balanced'.

    Returns:
        str: The unique 8-character ID for the saved conversation.
    """
    share_id = str(uuid.uuid4())[:8]  # Use first 8 chars for shorter URLs
    
    with connect() as conn:
        c = conn.cursor()

        # Ensure passages is a JSON string
        passages_json = json.dumps(passages) if isinstance(passages, (list, dict)) else passages

        c.execute('''
            INSERT INTO shared_conversations (id, question, answer, passages, mode)
            VALUES (?, ?, ?, ?, ?)
        ''', (share_id, question, answer, passages_json, mode))

        return share_id


def get_conversation(share_id: str) -> Optional[Dict[str, Any]]:
    """
    Retrieve a saved conversation by its ID.

    Args:
        share_id: The unique ID of the conversation to retrieve.

    Returns:
        Optional[Dict[str, Any]]: A dictionary containing the conversation data
        (id, question, answer, passages, mode, created_at) if found,
        otherwise None.
    """
    with connect() as conn:
        c = conn.cursor()

        c.execute('SELECT * FROM shared_conversations WHERE id = ?', (share_id,))
        row = c.fetchone()

        if row:
            return dict(row)
        return None


def get_recent_shared_conversations(limit: int = 10) -> List[Dict[str, Any]]:
    """
    Retrieve the most recently saved conversations.

    Args:
        limit: Maximum number of conversations to return.

    Returns:
        List[Dict[str, Any]]: List of conversation dictionaries.
    """
    with connect() as conn:
        c = conn.cursor()

        c.execute('''
            SELECT id, question, mode, created_at
            FROM shared_conversations
            ORDER BY created_at DESC
            LIMIT ?
        ''', (limit,))

        rows = c.fetchall()

        return [dict(row) for row in rows]


def get_shared_conversations_paginated(page: int = 1, limit: int = 20) -> Tuple[List[Dict[str, Any]], int]:
    """
    Retrieve shared conversations with pagination, along with total count.

    Args:
        page: Page number (1-indexed).
        limit: Max items per page.

    Returns:
        Tuple[List[Dict[str, Any]], int]: List of conversations and total count.
    """
    offset = (page - 1) * limit
    with connect() as conn:
        c = conn.cursor()

        # Get total count
        c.execute('SELECT COUNT(*) FROM shared_conversations')
        total_count = c.fetchone()[0]

        # Get page rows
        c.execute('''
            SELECT id, question, mode, created_at
            FROM shared_conversations
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        ''', (limit, offset))

        rows = c.fetchall()

        return [dict(row) for row in rows], total_count


def save_public_prayer(title: str, request: str) -> str:
    """Save a prayer request. It is not shown until approve_prayer() is called."""
    prayer_id = str(uuid.uuid4())[:8]
    with connect() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO public_prayers (id, title, request, approved)
            VALUES (?, ?, ?, 0)
        ''', (prayer_id, title, request))
        return prayer_id


def get_pending_prayers() -> List[Dict[str, Any]]:
    """Return prayer requests waiting for review, oldest first."""
    with connect() as conn:
        rows = conn.execute('SELECT * FROM public_prayers WHERE approved = 0 ORDER BY created_at')
        return [dict(row) for row in rows]


def approve_prayer(prayer_id: str) -> bool:
    """Put a prayer request on the wall."""
    with connect() as conn:
        return conn.execute('UPDATE public_prayers SET approved = 1 WHERE id = ?', (prayer_id,)).rowcount > 0


def delete_prayer(prayer_id: str) -> bool:
    """Remove a prayer request for good, waiting or on the wall."""
    with connect() as conn:
        return conn.execute('DELETE FROM public_prayers WHERE id = ?', (prayer_id,)).rowcount > 0


def increment_prayer_count(prayer_id: str) -> Optional[int]:
    """Count one more prayer for a request on the wall. Returns None if there is no such request."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('UPDATE public_prayers SET pray_count = pray_count + 1 WHERE id = ? AND approved = 1', (prayer_id,))
        c.execute('SELECT pray_count FROM public_prayers WHERE id = ? AND approved = 1', (prayer_id,))
        row = c.fetchone()
        return row[0] if row else None


def get_public_prayers(limit: int = 50, offset: int = 0) -> List[Dict[str, Any]]:
    """Retrieve public prayers."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('''
            SELECT id, title, request, pray_count, created_at
            FROM public_prayers
            WHERE approved = 1
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        ''', (limit, offset))
        rows = c.fetchall()
        return [dict(row) for row in rows]


def get_daily_devotional(date_str: str) -> Optional[Dict[str, Any]]:
    """Retrieve cached daily devotional for a specific date (YYYY-MM-DD)."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM daily_devotionals WHERE date_str = ?', (date_str,))
        row = c.fetchone()
        return dict(row) if row else None


def save_daily_devotional(date_str: str, verse_ref: str, verse_text: str, reflection: str, prayer: str):
    """Cache the daily devotional."""
    with connect() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT OR REPLACE INTO daily_devotionals (date_str, verse_ref, verse_text, reflection, prayer)
            VALUES (?, ?, ?, ?, ?)
        ''', (date_str, verse_ref, verse_text, reflection, prayer))


def increment_visit_count():
    """
    Increment the global visit counter.
    """
    with connect() as conn:
        c = conn.cursor()
        c.execute('INSERT OR IGNORE INTO stats (key, value) VALUES (?, ?)', ('visits', 0))
        c.execute('UPDATE stats SET value = value + 1 WHERE key = ?', ('visits',))


def get_visit_count() -> int:
    """
    Get the current global visit count.

    Returns:
        int: The number of visits.
    """
    with connect() as conn:
        c = conn.cursor()
        c.execute('SELECT value FROM stats WHERE key = ?', ('visits',))
        row = c.fetchone()
        return row[0] if row else 0


# Initialize DB on module load
init_db()
