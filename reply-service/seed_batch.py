"""
Seed multiple WhatsApp .txt exports in one pass, instead of running
seed_history.py by hand for each contact.

You need a mapping file (CSV) telling the script which .txt file belongs to
which contact's jid. Create mapping.csv like this:

    filename,jid
    john_export.txt,2348012345678@s.whatsapp.net
    sarah_export.txt,2347098765432@s.whatsapp.net
    family_group.txt,120363012345678901@g.us

(Don't try to derive a jid from a phone number by hand — some contacts use
the classic phone-based format (2348012345678@s.whatsapp.net), but many now
use WhatsApp's newer @lid format, an opaque ID with no relation to their
phone number. The reliable way to get a contact's real jid is to grab it
straight from your bot's own logs — msg.key.remoteJid — the next time they
message you, or from Baileys' contact store if you're using one. Group JIDs
(...@g.us) work the same way: log them, don't guess them.)

If some contact's export uses a different "--me" name than the rest (rare,
but can happen if you renamed your profile between chats), add an optional
third column:

    filename,jid,me
    old_export.txt,234...@s.whatsapp.net,Old Name

Usage:
    python seed_batch.py --dir ./exports --mapping mapping.csv --me "Alex" --dry-run
    python seed_batch.py --dir ./exports --mapping mapping.csv --me "Alex"
"""
import argparse
import csv
import os

import db
import seed_history as sh


def load_mapping(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def seed_one(path: str, jid: str, me: str, dry_run: bool, keep_media: bool, exclude: list[str], strip: list[str]):
    parsed = sh.parse_export(path)
    if not parsed:
        print("  No messages parsed — check the file format.")
        return

    senders_seen = {m["sender"] for m in parsed}
    if me not in senders_seen:
        print(f"  Warning: '--me {me}' not found among senders: {sorted(senders_seen)}")

    to_insert = []
    skipped = 0
    for m in parsed:
        if m["timestamp"] is None:
            skipped += 1
            continue

        m["message"] = sh.text_clean.clean_text(m["message"], strip)

        if not keep_media and sh.is_media_placeholder(m["message"]):
            skipped += 1
            continue
        if not m["message"].strip():
            skipped += 1
            continue
        if exclude and any(ex.lower() in m["message"].lower() for ex in exclude):
            skipped += 1
            continue
        role = "assistant" if m["sender"] == me else "user"
        to_insert.append({"role": role, "content": m["message"], "timestamp": m["timestamp"].isoformat()})

    if dry_run:
        print(f"  Would insert {len(to_insert)} messages ({skipped} skipped).")
    else:
        db.add_messages_batch(jid, to_insert)
        print(f"  Inserted {len(to_insert)} messages ({skipped} skipped).")


def main():
    parser = argparse.ArgumentParser(description="Batch-seed multiple WhatsApp exports.")
    parser.add_argument("--dir", required=True, help="Folder containing the exported .txt files")
    parser.add_argument("--mapping", required=True, help="CSV with columns: filename,jid[,me]")
    parser.add_argument("--me", default=None, help="Default --me name, used when a row has no 'me' column")
    parser.add_argument("--keep-media-placeholders", action="store_true")
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="Skip any message containing this text (case-insensitive). Repeatable.",
    )
    parser.add_argument(
        "--strip", action="append", default=[],
        help="Remove this exact text from message content (case-insensitive) instead of "
             "skipping the whole message. Repeatable. Known WhatsApp artifacts like "
             "'(edited)' are stripped automatically already.",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    db.init_db()
    rows = load_mapping(args.mapping)
    if not rows:
        print("Mapping file is empty.")
        return

    for row in rows:
        filename = row["filename"].strip()
        jid = row["jid"].strip()
        me = (row.get("me") or "").strip() or args.me

        print(f"\n=== {filename} -> {jid} ===")

        if not me:
            print("  Skipped: no --me name given (pass --me, or add a 'me' column for this row).")
            continue

        path = os.path.join(args.dir, filename)
        if not os.path.exists(path):
            print(f"  Skipped: file not found at {path}")
            continue

        seed_one(path, jid, me, args.dry_run, args.keep_media_placeholders, args.exclude, args.strip)

    print("\nDone." if not args.dry_run else "\nDry run complete — nothing written.")


if __name__ == "__main__":
    main()