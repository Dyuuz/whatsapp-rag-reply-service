"""
FastAPI service that generates WhatsApp replies using an LLM (Claude or
Gemini), grounded in each contact's conversation history via a RAG
(retrieval-augmented generation) layer stored in SQLite.

Your Baileys bot calls POST /reply with the sender's JID and their new
message; this service stores it, pulls:
  1. a small recency window (the last few messages, for conversational flow)
  2. the top-k messages from that contact's FULL history that are
     semantically similar to the incoming message (for long-tail recall —
     things said weeks or months ago that are still relevant)
then asks the configured provider for a reply grounded in both, stores the
reply, and returns it for Baileys to send back on WhatsApp.

Set AI_PROVIDER=anthropic or AI_PROVIDER=gemini in .env to choose which
model generates replies. Only that provider's API key is required.
"""
import os
import re
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

import db

load_dotenv()

WA_API_KEY = os.getenv("WA_API_KEY")

AI_PROVIDER = os.getenv("AI_PROVIDER", "anthropic").strip().lower()  # "anthropic" or "gemini"
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview")  # confirmed free tier for new keys as of Aug 2026

HISTORY_LIMIT = int(os.getenv("HISTORY_LIMIT", "10"))       # recency window sent as real turns
RETRIEVAL_TOP_K = int(os.getenv("RETRIEVAL_TOP_K", "8"))    # semantically retrieved messages
MAX_REPLY_TOKENS = int(os.getenv("MAX_REPLY_TOKENS", "300"))

CONFIDENCE_THRESHOLD = float(os.getenv("CONFIDENCE_THRESHOLD", "0.35"))

# Generic style fallback: a shared pool (built by build_generic_pool.py)
# containing your own messages pulled from across ALL contacts. Used as a
# tone reference for contacts who don't have much history of their own yet.
GENERIC_JID = os.getenv("GENERIC_JID", "__generic__")
GENERIC_FALLBACK_TOP_K = int(os.getenv("GENERIC_FALLBACK_TOP_K", "6"))

BASE_SYSTEM_PROMPT = os.getenv(
    "SYSTEM_PROMPT",
    "You are replying to WhatsApp messages as this person, based on the "
    "conversation history provided. Match the tone, length, slang, and "
    "punctuation style already shown in the history. Keep replies short and "
    "casual, like a real WhatsApp message — no signatures, no over-explaining, no dash or unnecessary punctuation. "
    "Reply with exactly ONE message — never list multiple phrasing options, "
    "never label parts of your answer (e.g. 'Option 1', 'Option 2'), and "
    "never include any meta-commentary about the reply itself. "
    "Filler words like 'lol', 'lmao', or 'fr' should only appear when the "
    "moment actually calls for them (something genuinely funny, ironic, or "
    "low-effort) — not as a reflex just because they showed up in recent "
    "messages. Most replies shouldn't need one at all.",
)

# Safety net for the instruction above: strips stray "Option 2:", "Option 3:*",
# etc. prefixes from the front of a reply, in case the model ignores it anyway.
REPLY_SANITIZE_PATTERNS = [
    re.compile(r"^\s*Option\s*\d+\s*:?\s*\*?\s*", re.IGNORECASE),
]


def sanitize_reply(text: str) -> str:
    for pattern in REPLY_SANITIZE_PATTERNS:
        text = pattern.sub("", text)
    return text.strip()

if not WA_API_KEY and os.getenv("ALLOW_NO_AUTH", "").strip().lower() != "true":
    raise RuntimeError(
        "WA_API_KEY is not set. Set it in .env, or set ALLOW_NO_AUTH=true "
        "for local experiments only."
    )

if AI_PROVIDER not in ("anthropic", "gemini"):
    raise RuntimeError(f"AI_PROVIDER must be 'anthropic' or 'gemini', got: {AI_PROVIDER!r}")

anthropic_client = None
gemini_client = None

if AI_PROVIDER == "anthropic":
    if not ANTHROPIC_API_KEY:
        raise RuntimeError(
            "AI_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set. "
            "Set it in .env, or switch AI_PROVIDER=gemini."
        )
    import anthropic
    anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
else:  # gemini
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "AI_PROVIDER=gemini but GEMINI_API_KEY is not set. Get a free key at "
            "https://aistudio.google.com and set it in .env, or switch AI_PROVIDER=anthropic."
        )
    from google import genai
    from google.genai import types as genai_types
    gemini_client = genai.Client(api_key=GEMINI_API_KEY)

app = FastAPI(title="WhatsApp AI Reply Service")

db.init_db()


class ReplyRequest(BaseModel):
    jid: str # e.g. "100000000000000@lid"
    message: str # the incoming WhatsApp message text
    sender_name: Optional[str] = None  # optional, purely informational


class ReplyResponse(BaseModel):
    reply: Optional[str] = None
    

def verify_api_key(x_api_key: Optional[str]):
    if not WA_API_KEY:
        return  # auth disabled if no key configured
    if x_api_key != WA_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing x-api-key")


def format_retrieved_context(relevant: list[dict]) -> str:
    """Turns retrieved messages into a plain-text block for the system
    prompt. These are NOT contiguous turns (they come from all over the
    contact's history), so they're injected as reference material rather
    than as fake conversation turns in the messages list."""
    if not relevant:
        return ""
    lines = []
    for m in relevant:
        who = "them" if m["role"] == "user" else "you"
        date = m["timestamp"].split("T")[0]
        lines.append(f"[{date}] {who}: {m['content']}")
    return (
        "\n\nHere are some other messages from earlier in your conversation "
        "history with this contact that may be relevant to the message "
        "you're replying to now (topic, inside jokes, facts they've "
        "mentioned, prior commitments, etc). Use them for context only — "
        "don't just repeat them back:\n\n" + "\n".join(lines)
    )


def generate_reply(system_prompt: str, messages: list[dict]) -> str:
    """Dispatches to whichever provider is configured via AI_PROVIDER.
    `messages` is a list of {"role": "user"|"assistant", "content": str},
    oldest first. Returns the generated reply text (raises on failure —
    callers turn that into an HTTP error)."""
    if AI_PROVIDER == "anthropic":
        completion = anthropic_client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=MAX_REPLY_TOKENS,
            system=system_prompt,
            messages=messages,
        )
        return "".join(block.text for block in completion.content if block.type == "text").strip()

    else:  # gemini
        # Gemini uses "model" instead of "assistant" for the model's own turns.
        contents = [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
            for m in messages
        ]
        response = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=MAX_REPLY_TOKENS,
                # thinking_config=genai_types.ThinkingConfig(thinking_level="low"),
            ),
        )
        
        if response.candidates and response.candidates[0].finish_reason == genai_types.FinishReason.MAX_TOKENS:
            print(f"Gemini hit MAX_TOKENS — thoughts_token_count={response.usage_metadata.thoughts_token_count}, "
            f"total={response.usage_metadata.total_token_count}")
        
        # print("finish_reason:", response.candidates[0].finish_reason if response.candidates else None)
        # print("raw response:", response)
        return (response.text or "").strip()


def format_generic_style_context(examples: list[dict]) -> str:
    """Formats messages pulled from the generic style pool — YOUR OWN
    messages from other contacts, used purely as a tone/voice reference
    when the current contact doesn't have enough history of their own
    yet. Deliberately worded to warn the model these are NOT this
    contact's history and carry no facts about them."""
    if not examples:
        return ""
    lines = [f"- {e['content']}" for e in examples]
    return (
        "\n\nYou don't have much conversation history with this specific "
        "contact yet. Here are some examples of YOUR OWN typical texting "
        "style pulled from other conversations, for tone/voice reference "
        "ONLY — these are not things you said to this contact and contain "
        "no facts about them. Do not repeat their content, just match the "
        "general style (length, slang, punctuation):\n\n" + "\n".join(lines)
    )


@app.post("/reply", response_model=ReplyResponse)
def reply(req: ReplyRequest, x_api_key: Optional[str] = Header(default=None)):
    verify_api_key(x_api_key)

    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Empty message")

    # 1. Check how much history this contact already has
    prior_message_count = db.count_messages(req.jid)

    # 1b. Brand-new contact, no seeded history — don't store anything and
    #     don't generate a reply. Once you've manually seeded history for
    #     this jid, subsequent messages will flow through normally.
    if prior_message_count == 0:
        print(f"No seeded history for {req.jid} — skipping store and auto-reply")
        return ReplyResponse(reply=None)

    # 2. Store the incoming message (this also embeds it for future retrieval)
    db.add_message(req.jid, "user", req.message)

    # 3. Recency window — the actual conversational turns sent to the model
    recent = db.get_history(req.jid, limit=HISTORY_LIMIT)
    recent_ids = {m["id"] for m in recent}
    messages = [{"role": h["role"], "content": h["content"]} for h in recent]

    # Anthropic requires the message list to start with a "user" turn
    while messages and messages[0]["role"] != "user":
        messages.pop(0)

    if not messages:
        raise HTTPException(status_code=500, detail="No usable history to send to the model")

    # 4. Semantic retrieval — pull relevant messages from anywhere in this
    #    contact's full history, excluding anything already in the recency
    #    window so nothing is duplicated in the prompt
    relevant = db.get_relevant_history(
        req.jid, query_text=req.message, top_k=RETRIEVAL_TOP_K, exclude_ids=recent_ids
    )
    
    # Confidence gate: if we have history for this contact but nothing
    # retrieved is meaningfully similar to the incoming message, this is
    # unfamiliar territory — hold instead of guessing.
    top_score = max((m["score"] for m in relevant), default=0.0)
    if prior_message_count >= HISTORY_LIMIT and top_score < CONFIDENCE_THRESHOLD:
        print(f"Low confidence ({top_score:.3f}) for {req.jid} — holding reply for review: {req.message!r}")
        # the incoming message was already stored in step 2; just don't auto-reply
        return ReplyResponse(reply=None)
    
    system_prompt = BASE_SYSTEM_PROMPT + format_retrieved_context(relevant)

    # 5. If this contact doesn't have relevant history of their own yet,
    # No topically-relevant history for this message — fall back to the
    # generic style pool so the model still has some tone reference to draw on.
    if not relevant and req.jid != GENERIC_JID:
        generic_examples = db.get_relevant_history(
            GENERIC_JID, query_text=req.message, top_k=GENERIC_FALLBACK_TOP_K
        )
        system_prompt += format_generic_style_context(generic_examples)

    # 6. Ask the configured provider (Claude or Gemini) for a reply
    try:
        reply_text = generate_reply(system_prompt, messages)
        
    except Exception as e:
        print(f"AI generation failed: {e}")
        raise HTTPException(status_code=502, detail=f"AI generation failed: {e}")

    reply_text = sanitize_reply(reply_text)

    if not reply_text:
        raise HTTPException(status_code=502, detail="Empty response from model")

    # 7. Store the reply so it's part of history (and searchable) next time
    db.add_message(req.jid, "assistant", reply_text)
    return ReplyResponse(reply=reply_text)


@app.get("/history/{jid}")
def view_history(jid: str, limit: int = 50, x_api_key: Optional[str] = Header(default=None)):
    """Debug endpoint — inspect recent stored history for a contact."""
    verify_api_key(x_api_key)
    return {"jid": jid, "count": db.count_messages(jid), "history": db.get_history(jid, limit=limit)}


@app.get("/relevant/{jid}")
def view_relevant(jid: str, query: str, top_k: int = 8, x_api_key: Optional[str] = Header(default=None)):
    """Debug endpoint — see what the retrieval layer would surface for a
    given query, without generating a reply."""
    verify_api_key(x_api_key)
    return {"jid": jid, "query": query, "relevant": db.get_relevant_history(jid, query, top_k=top_k)}


@app.get("/health")
def health():
    return {"status": "ok", "ai_provider": AI_PROVIDER}