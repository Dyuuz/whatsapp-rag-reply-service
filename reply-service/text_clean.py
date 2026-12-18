"""
Shared text-cleaning helpers, used when seeding WhatsApp exports.

Add new known export artifacts to DEFAULT_PATTERNS below as you spot
them (e.g. "(edited)") — they get stripped automatically, no flag needed.
For one-off strings you don't want baked in permanently, use --strip on
seed_history.py / seed_batch.py instead.
"""
import re

# Known WhatsApp export artifacts, stripped automatically from every
# message. Add more here as you encounter them.
DEFAULT_PATTERNS = [
    re.compile(r"\s*\(edited\)\s*$", re.IGNORECASE),  # WhatsApp appends this to edited messages
]


def clean_text(text: str, extra_substrings: list[str] | None = None) -> str:
    """Strips known WhatsApp export artifacts (DEFAULT_PATTERNS), plus any
    extra literal substrings the caller passes in (case-insensitive,
    matched as plain text, not regex — safe for anything a user types on
    the command line)."""
    for pattern in DEFAULT_PATTERNS:
        text = pattern.sub("", text)
    if extra_substrings:
        for s in extra_substrings:
            if s:
                text = re.sub(re.escape(s), "", text, flags=re.IGNORECASE)
    return text.strip()