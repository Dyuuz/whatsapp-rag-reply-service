"""
Clean up stored messages — either ones matching given text (e.g. removing
canned fallback replies like "Thanks for your message! I'll get back to
you shortly." that got seeded or logged by mistake before you added
--exclude filtering), or ALL messages for a contact when you want a clean
slate before re-seeding.

Always run with --dry-run first to see exactly what would be deleted.

Usage:
    # Preview matches for one contact
    python clean_history.py --jid 100000000000000@lid --contains "Thanks for your message" --dry-run

    # Actually delete them
    python clean_history.py --jid 100000000000000@lid --contains "Thanks for your message"

    # Across ALL contacts (omit --jid, keep --contains)
    python clean_history.py --contains "Thanks for your message" --dry-run

    # Wipe EVERY message for one contact (omit --contains) — --jid is
    # required here, since omitting both would wipe the entire DB
    python clean_history.py --jid 100000000000000@lid --dry-run
    python clean_history.py --jid 100000000000000@lid
"""
import argparse

import db


def main():
    parser = argparse.ArgumentParser(description="Delete stored messages, filtered by text or wiped entirely for a jid.")
    parser.add_argument("--jid", default=None, help="Limit to this contact (required if --contains is omitted)")
    parser.add_argument(
        "--contains", action="append", default=None,
        help="Delete messages containing this text (case-insensitive). Repeatable. "
             "If omitted entirely, ALL messages for --jid are deleted instead (--jid becomes required).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show matches without deleting")
    args = parser.parse_args()

    if not args.contains and not args.jid:
        parser.error("--jid is required when --contains is omitted (refusing to wipe the entire DB).")

    db.init_db()

    if args.contains:
        matches = db.find_messages_containing(args.jid, args.contains)
    else:
        matches = db.get_all_messages(args.jid)

    if not matches:
        print("No matching messages found.")
        return

    print(f"Found {len(matches)} matching message(s):\n")
    for m in matches:
        date = m["timestamp"].replace("T", " ").split(".")[0]
        print(f"  [{date}] jid={m['jid']} role={m['role']}: {m['content']!r}")

    if args.dry_run:
        print(f"\nDry run — nothing deleted. Rerun without --dry-run to delete these {len(matches)} message(s).")
    else:
        if args.contains:
            deleted = db.delete_messages_containing(args.jid, args.contains)
        else:
            deleted = db.delete_all_messages(args.jid)
        print(f"\nDeleted {deleted} message(s).")


if __name__ == "__main__":
    main()