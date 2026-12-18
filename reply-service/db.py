"""
SQLite-backed conversation history store, with a RAG retrieval layer on top.

Each row is a single message, tagged with:
  - jid:       the WhatsApp contact/group identifier this message belongs to
  - role:      'user' (the other person) or 'assistant' (the bot's own account)
  - content:   message text
  - timestamp: ISO-8601 string, used for ordering
  - embedding: sentence embedding of `content`, stored as raw float32 bytes,
               used for semantic search via get_relevant_history()
"""
import os
import sqlite3
from datetime import datetime, timezone

import numpy as np
from dotenv import load_dotenv

import embeddings

load_dotenv()

DB_PATH = os.getenv("DB_PATH", "chat_history.db")


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_connection()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            jid TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user','assistant')),
            content TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            embedding BLOB
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_jid_ts ON messages(jid, timestamp)")
    # Migration for DBs created before RAG support was added.
    try:
        conn.execute("ALTER TABLE messages ADD COLUMN embedding BLOB")
    except sqlite3.OperationalError:
        pass  # column already exists
    conn.commit()
    conn.close()


def add_message(jid: str, role: str, content: str, timestamp: str | None = None):
    """Insert a single message, embedding it immediately. Used for live
    incoming/outgoing messages in the /reply flow."""
    ts = timestamp or datetime.now(timezone.utc).isoformat()
    vec = embeddings.embed_text(content)
    conn = get_connection()
    conn.execute(
        "INSERT INTO messages (jid, role, content, timestamp, embedding) VALUES (?, ?, ?, ?, ?)",
        (jid, role, content, ts, embeddings.to_blob(vec)),
    )
    conn.commit()
    conn.close()


def add_messages_batch(jid: str, rows: list[dict]):
    """Bulk insert with batched embedding — used by seed_history.py so
    seeding a large export doesn't take one model call per line.

    rows: [{"role": ..., "content": ..., "timestamp": ...}, ...]
    """
    if not rows:
        return
    texts = [r["content"] for r in rows]
    vecs = embeddings.embed_texts(texts)
    conn = get_connection()
    conn.executemany(
        "INSERT INTO messages (jid, role, content, timestamp, embedding) VALUES (?, ?, ?, ?, ?)",
        [
            (jid, r["role"], r["content"], r["timestamp"], embeddings.to_blob(vecs[i]))
            for i, r in enumerate(rows)
        ],
    )
    conn.commit()
    conn.close()


def get_history(jid: str, limit: int = 20):
    """Returns the last `limit` messages for a jid, oldest first. This is
    the recency window — used for immediate conversational flow, separate
    from the semantic retrieval below."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, role, content, timestamp FROM messages WHERE jid = ? ORDER BY timestamp DESC LIMIT ?",
        (jid, limit),
    ).fetchall()
    conn.close()
    return list(reversed([dict(r) for r in rows]))


def get_relevant_history(jid: str, query_text: str, top_k: int = 8, exclude_ids: set | None = None):
    """Semantic search over this contact's full history: returns the top_k
    messages whose embedding is most similar to query_text, oldest-first.

    exclude_ids lets the caller skip messages already covered by the
    recency window (get_history), so the same message doesn't show up
    twice in the prompt.
    """
    exclude_ids = exclude_ids or set()
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, role, content, timestamp, embedding FROM messages WHERE jid = ? AND embedding IS NOT NULL",
        (jid,),
    ).fetchall()
    conn.close()

    rows = [r for r in rows if r["id"] not in exclude_ids]
    if not rows:
        return []

    query_vec = embeddings.embed_text(query_text)
    matrix = np.stack([embeddings.from_blob(r["embedding"]) for r in rows])
    sims = embeddings.cosine_sim_matrix(query_vec, matrix)

    k = min(top_k, len(rows))
    top_idx = np.argsort(-sims)[:k]
    selected = [(rows[i], float(sims[i])) for i in top_idx]
    selected.sort(key=lambda pair: pair[0]["timestamp"])  # chronological, easier for the model to read
    return [
        {"id": r["id"], "role": r["role"], "content": r["content"], "timestamp": r["timestamp"], "score": score}
        for r, score in selected
    ]


def prune_history(jid: str, keep_last: int = 200):
    """Deletes all but the most recent `keep_last` messages for a jid.

    Note: this shrinks the pool available to get_relevant_history too — if
    you want long-tail semantic recall to keep working, raise keep_last
    well above your usual HISTORY_LIMIT, or skip pruning for jids you want
    fully searchable.
    """
    conn = get_connection()
    conn.execute(
        """
        DELETE FROM messages WHERE jid = ? AND id NOT IN (
            SELECT id FROM messages WHERE jid = ? ORDER BY timestamp DESC LIMIT ?
        )
        """,
        (jid, jid, keep_last),
    )
    conn.commit()
    conn.close()


def count_messages(jid: str) -> int:
    conn = get_connection()
    row = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE jid = ?", (jid,)).fetchone()
    conn.close()
    return row["c"]


def get_all_messages(jid: str):
    """Returns every stored message for a jid (oldest first). Used by
    clean_history.py to preview a full wipe when no --contains filter is
    given."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, jid, role, content, timestamp FROM messages WHERE jid = ? ORDER BY timestamp",
        (jid,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_all_messages(jid: str) -> int:
    """Deletes every stored message for a jid. Returns the number of rows
    deleted. Used by clean_history.py when no --contains filter is given —
    i.e. a full wipe for that contact, ahead of a clean re-seed."""
    conn = get_connection()
    count = conn.execute("SELECT COUNT(*) AS c FROM messages WHERE jid = ?", (jid,)).fetchone()["c"]
    conn.execute("DELETE FROM messages WHERE jid = ?", (jid,))
    conn.commit()
    conn.close()
    return count


def find_messages_containing(jid: str | None, contains: list[str]):
    """Preview which stored messages contain any of the given substrings
    (case-insensitive). Pass jid=None to search across all contacts."""
    if not contains:
        return []
    conn = get_connection()
    if jid:
        rows = conn.execute(
            "SELECT id, jid, role, content, timestamp FROM messages WHERE jid = ?", (jid,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT id, jid, role, content, timestamp FROM messages").fetchall()
    conn.close()

    lowered = [c.lower() for c in contains]
    matches = [r for r in rows if any(c in r["content"].lower() for c in lowered)]
    return [dict(r) for r in matches]


def delete_messages_containing(jid: str | None, contains: list[str]) -> int:
    """Deletes stored messages containing any of the given substrings
    (case-insensitive). Pass jid=None to delete across all contacts.
    Returns the number of rows deleted."""
    matches = find_messages_containing(jid, contains)
    if not matches:
        return 0
    ids = [m["id"] for m in matches]
    conn = get_connection()
    conn.executemany("DELETE FROM messages WHERE id = ?", [(i,) for i in ids])
    conn.commit()
    conn.close()
    return len(ids)