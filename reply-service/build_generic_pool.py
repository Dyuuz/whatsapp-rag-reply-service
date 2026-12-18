"""
Builds/refreshes the generic style pool: collects YOUR OWN (role=assistant)
messages from every real contact into one shared jid, so brand-new or
nearly-empty contacts still get a tone reference via the same semantic
retrieval path main.py already uses — see GENERIC_JID / GENERIC_FALLBACK_*
in main.py.

Safe to re-run any time you seed new contacts — already-pooled content
(matched by exact text) is skipped, so this only ever adds what's new.

Usage:
    python build_generic_pool.py
    python build_generic_pool.py --pool-jid __generic__
    python build_generic_pool.py --limit-per-jid 50   
    # cap how many messages
    # each contact can
    # contribute, so one
    # very active contact
    # doesn't dominate
    # the pool's voice
    python build_generic_pool.py --dry-run
"""

from dotenv import load_dotenv
import argparse
import db
import os

load_dotenv()

DEFAULT_POOL_JID = os.getenv("GENERIC_JID")


def build_pool(pool_jid: str, limit_per_jid: int | None, dry_run: bool):
    conn = db.get_connection()

    jids = [
        r["jid"]
        for r in conn.execute("SELECT DISTINCT jid FROM messages WHERE jid != ?", (pool_jid,)).fetchall()
    ]

    if not jids:
        print("No other contacts have any history yet — nothing to pool from.")
        conn.close()
        return

    already_pooled = {
        r["content"] for r in conn.execute("SELECT content FROM messages WHERE jid = ?", (pool_jid,)).fetchall()
    }

    to_insert = []
    per_jid_counts = {}
    for jid in jids:
        query = "SELECT content, timestamp FROM messages WHERE jid = ? AND role = 'assistant' ORDER BY timestamp DESC"
        params = [jid]
        if limit_per_jid:
            query += " LIMIT ?"
            params.append(limit_per_jid)
        rows = conn.execute(query, params).fetchall()

        added_for_jid = 0
        for r in rows:
            if r["content"] not in already_pooled:
                to_insert.append({"role": "assistant", "content": r["content"], "timestamp": r["timestamp"]})
                already_pooled.add(r["content"])  # avoid duplicates within this same run too
                added_for_jid += 1
        if added_for_jid:
            per_jid_counts[jid] = added_for_jid

    conn.close()

    if not to_insert:
        print("Nothing new to add — the generic pool is already up to date.")
        return

    print(f"Would add {len(to_insert)} new message(s) to '{pool_jid}' from {len(per_jid_counts)} contact(s):")
    for jid, count in per_jid_counts.items():
        print(f"  {jid}: +{count}")

    if dry_run:
        print("\nDry run — nothing written. Rerun without --dry-run to commit.")
        return

    print("\nEmbedding and inserting...")
    db.add_messages_batch(pool_jid, to_insert)
    print("Done.")


def main():
    parser = argparse.ArgumentParser(
        description="Build/refresh the generic tone-reference pool from your own messages across all contacts."
    )
    parser.add_argument("--pool-jid", default=DEFAULT_POOL_JID, help="jid to store the pool under (default: __generic__)")
    parser.add_argument(
        "--limit-per-jid", type=int, default=None,
        help="Cap how many of your messages each contact can contribute (most recent first)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show what would be added without writing")
    args = parser.parse_args()

    db.init_db()
    build_pool(args.pool_jid, args.limit_per_jid, args.dry_run)


if __name__ == "__main__":
    main()