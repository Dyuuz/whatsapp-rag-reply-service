"""
Backfill embeddings for messages already in the DB from before RAG support
was added (or any row where embedding is NULL for another reason).

You only need to run this once per existing chat_history.db.

Usage:
    python backfill_embeddings.py            # all contacts
    python backfill_embeddings.py --jid 2348012345678@s.whatsapp.net
"""
import argparse

import db
import embeddings


def backfill(jid: str | None = None):
    conn = db.get_connection()
    if jid:
        rows = conn.execute(
            "SELECT id, content FROM messages WHERE jid = ? AND embedding IS NULL", (jid,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT id, content FROM messages WHERE embedding IS NULL").fetchall()

    if not rows:
        print("Nothing to backfill — every row already has an embedding.")
        conn.close()
        return

    print(f"Backfilling {len(rows)} messages...")
    texts = [r["content"] for r in rows]
    vecs = embeddings.embed_texts(texts)

    conn.executemany(
        "UPDATE messages SET embedding = ? WHERE id = ?",
        [(embeddings.to_blob(vecs[i]), rows[i]["id"]) for i in range(len(rows))],
    )
    conn.commit()
    conn.close()
    print(f"Done. Backfilled {len(rows)} messages.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill missing embeddings in the chat history DB.")
    parser.add_argument("--jid", default=None, help="Only backfill this jid (default: all contacts)")
    args = parser.parse_args()
    db.init_db()
    backfill(args.jid)
