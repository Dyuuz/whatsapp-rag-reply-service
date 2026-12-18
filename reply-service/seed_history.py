"""
Seed the SQLite conversation history from a WhatsApp .txt chat export.

Usage:
    python seed_history.py --file chat.txt --jid 2348012345678@s.whatsapp.net --me "Alex"

--me must exactly match the display name the bot's own account has in the
export (copy it straight from the .txt file, emoji and all). Every message
from that name is stored as role=assistant; every other message in the file
is stored as role=user.

Add --dry-run first to sanity-check the parsing before writing to the DB.
"""
import argparse
import re
import sys
from datetime import datetime

import db
import text_clean

# Matches: [DD/MM/YYYY, HH:MM:SS] Name: message
# Also handles: 2-digit years, missing seconds, 12-hour AM/PM times, and a
# leading U+200E "left-to-right mark" WhatsApp sometimes inserts before the
# timestamp (common on system/media lines).
LINE_RE = re.compile(
    r"^\u200e?\[(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*"
    r"(?P<time>\d{1,2}:\d{2}(:\d{2})?(?:\s?[APap][Mm])?)\]\s*"
    r"(?P<sender>[^:]+):\s(?P<message>.*)$"
)

MEDIA_MARKERS = (
    "sticker omitted",
    "image omitted",
    "video omitted",
    "audio omitted",
    "document omitted",
    "gif omitted",
    "<attached:",
    "missed voice call",
    "missed video call",
)

DATE_FORMATS = ["%d/%m/%Y", "%d/%m/%y"]
TIME_FORMATS = ["%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"]


def parse_timestamp(date_str: str, time_str: str):
    for df in DATE_FORMATS:
        for tf in TIME_FORMATS:
            try:
                return datetime.strptime(f"{date_str} {time_str}", f"{df} {tf}")
            except ValueError:
                continue
    return None


def is_media_placeholder(text: str) -> bool:
    lowered = text.strip().lstrip("\u200e").strip().lower()
    return any(lowered.startswith(m) for m in MEDIA_MARKERS)


def parse_export(path: str):
    """Yields dicts {sender, message, timestamp}, merging multi-line messages
    (lines that don't start with a new '[date, time]' stamp belong to the
    previous message)."""
    messages = []
    current = None

    with open(path, encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.rstrip("\n")
            match = LINE_RE.match(line)
            if match:
                if current:
                    messages.append(current)
                sender = match.group("sender").strip()
                text = match.group("message").strip("\u200e").strip()
                ts = parse_timestamp(match.group("date"), match.group("time"))
                current = {"sender": sender, "message": text, "timestamp": ts}
            else:
                if current is not None and line.strip():
                    current["message"] += "\n" + line.strip()
    if current:
        messages.append(current)
    return messages


def main():
    parser = argparse.ArgumentParser(description="Seed SQLite history from a WhatsApp export.")
    parser.add_argument("--file", required=True, help="Path to the WhatsApp .txt export")
    parser.add_argument(
        "--jid", required=True,
        help="WhatsApp JID to store this history under, e.g. 2348012345678@s.whatsapp.net",
    )
    parser.add_argument(
        "--me", required=True,
        help="Exact display name of the bot's own account, as it appears in the export",
    )
    parser.add_argument(
        "--keep-media-placeholders", action="store_true",
        help="Store lines like 'sticker omitted' instead of skipping them",
    )
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="Skip any message containing this text (case-insensitive). Repeatable, "
             "e.g. --exclude \"Thanks for your message\" --exclude \"end-to-end encrypted\". "
             "Use this to strip out fallback/canned bot replies or system notices before seeding.",
    )
    parser.add_argument(
        "--strip", action="append", default=[],
        help="Remove this exact text from message content (case-insensitive), instead of "
             "skipping the whole message. Repeatable. Known WhatsApp artifacts like "
             "'(edited)' are already stripped automatically — use this for anything new "
             "you spot that isn't yet a built-in default (see text_clean.py).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Parse and print, don't write to the DB")
    args = parser.parse_args()

    db.init_db()

    parsed = parse_export(args.file)
    if not parsed:
        print("No messages parsed — check the file format.", file=sys.stderr)
        sys.exit(1)

    senders_seen = {m["sender"] for m in parsed}
    if args.me not in senders_seen:
        print(
            f"Warning: '--me {args.me}' doesn't exactly match any sender found in the file.\n"
            f"Senders found: {sorted(senders_seen)}",
            file=sys.stderr,
        )

    to_insert = []
    skipped = 0
    for m in parsed:
        if m["timestamp"] is None:
            skipped += 1
            continue

        m["message"] = text_clean.clean_text(m["message"], args.strip)

        if not args.keep_media_placeholders and is_media_placeholder(m["message"]):
            skipped += 1
            continue
        if not m["message"].strip():
            skipped += 1
            continue
        if args.exclude and any(ex.lower() in m["message"].lower() for ex in args.exclude):
            skipped += 1
            continue

        role = "assistant" if m["sender"] == args.me else "user"
        ts_iso = m["timestamp"].isoformat()

        if args.dry_run:
            print(f"[{ts_iso}] ({role:9s}) {m['sender']}: {m['message']!r}")
        else:
            to_insert.append({"role": role, "content": m["message"], "timestamp": ts_iso})

    if args.dry_run:
        print(f"\nDry run: would insert {len(parsed) - skipped} messages ({skipped} skipped).")
    else:
        # Batched so embeddings are computed in one call instead of one per
        # line — much faster for large exports (thousands of messages).
        print(f"Embedding and inserting {len(to_insert)} messages (this may take a moment)...")
        db.add_messages_batch(args.jid, to_insert)
        print(f"Inserted {len(to_insert)} messages into jid={args.jid} ({skipped} skipped).")


if __name__ == "__main__":
    main()