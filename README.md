# WhatsApp RAG Reply Service

A personal WhatsApp auto-reply assistant that answers in your own voice, grounded in each contact's conversation history.

It is two small services:

| Service | Stack | Job |
|---|---|---|
| `bridge/` | Node.js, Baileys, Express | Holds the WhatsApp session, forwards incoming text to the reply service, sends back the answer |
| `reply-service/` | Python, FastAPI, SQLite, sentence-transformers | Stores history, retrieves relevant context, asks Claude or Gemini for the reply |

```
WhatsApp ──► bridge (Baileys) ──POST /reply──► reply-service (FastAPI)
                ▲                                   │ 1. recency window (last N messages)
                │                                   │ 2. semantic retrieval (top-k from the whole history)
                └──────────── reply text ◄──────────┘ 3. LLM (Claude or Gemini) ─► store reply
```

## How a reply is built

1. **Opt-in per contact.** A contact with no stored history gets no auto-reply. You enable a contact by seeding their history from a WhatsApp export.
2. **Recency window.** The last `HISTORY_LIMIT` messages go to the model as real conversation turns.
3. **Semantic retrieval.** Every message is embedded locally (`all-MiniLM-L6-v2`, 384 dimensions, no API key or per-call cost) and stored in SQLite. The `RETRIEVAL_TOP_K` messages from that contact's *entire* history closest in meaning to the incoming message are added to the system prompt, so the bot can recall something said months ago.
4. **Confidence gate.** If the contact has history but nothing retrieved is similar enough to the message (`CONFIDENCE_THRESHOLD`), the service returns no reply instead of guessing, and the message is left for you.
5. **Generic style fallback.** If nothing relevant is retrieved, the service pulls examples of your own messages from a shared pool (built from all your seeded chats) as a tone reference, clearly labelled as not belonging to this contact.
6. **Provider switch.** `AI_PROVIDER=anthropic|gemini` selects the model. Only that provider's key is required.

The bridge replies only in individual chats (never groups), shows a typing indicator, waits a random `REPLY_DELAY_MIN`–`REPLY_DELAY_MAX` seconds, quotes the original message, queues sends while disconnected, and reconnects automatically. If the reply service is down it sends `FALLBACK_REPLY`.

## Quick start (Docker)

```bash
cp bridge/.env.example bridge/.env
cp reply-service/.env.example reply-service/.env
# set the same WA_API_KEY in both files, and your provider key in reply-service/.env

docker compose up --build
# scan the QR code printed by the bridge with WhatsApp > Linked devices
```

Then seed at least one contact so the bot has something to reply from (see below). The first start downloads the embedding model (about 90 MB) once.

### Without Docker

```bash
cd reply-service && pip install -r requirements.txt && uvicorn main:app --port 8000
cd bridge && npm install && npm start
```

## Seed a contact from a WhatsApp export

Export the chat (chat menu, More, Export chat, Without media), then:

```bash
cd reply-service
python seed_history.py --file examples/sample_chat.txt \
  --jid "100000000000000@lid" --me "Alex" --dry-run     # check parsing first
python seed_history.py --file examples/sample_chat.txt \
  --jid "100000000000000@lid" --me "Alex"
python build_generic_pool.py                            # optional: shared style pool
```

`--me` must match your display name in the export exactly. Your messages are stored as `assistant`, everything else as `user`. `examples/sample_chat.txt` is a made-up chat for trying the pipeline. `COMMANDS.md` lists every script (batch seeding, backfill, cleaning).

Try it without WhatsApp:

```bash
curl -X POST http://localhost:8000/reply \
  -H "x-api-key: $WA_API_KEY" -H "Content-Type: application/json" \
  -d '{"jid":"100000000000000@lid","message":"are we still on for the concert?"}'
```

## API (reply-service)

| Endpoint | Purpose |
|---|---|
| `POST /reply` | Body `{jid, message, sender_name?}`, returns `{reply}` (`null` means "do not reply") |
| `GET /history/{jid}?limit=50` | Inspect stored history |
| `GET /relevant/{jid}?query=...&top_k=8` | See what retrieval surfaces, without calling the model |
| `GET /health` | Liveness and active provider |

All except `/health` need the `x-api-key` header. The service will not start without `WA_API_KEY` unless `ALLOW_NO_AUTH=true`.

## Configuration

See `bridge/.env.example` and `reply-service/.env.example`; every variable has a default except the keys.

## Responsible use

- Use it on your own number, for contacts you have chosen to enable, and tell them replies may be automated.
- Message text is sent to the LLM provider you configure. History and embeddings stay in your local SQLite file.
- The bridge uses Baileys, an unofficial WhatsApp Web client. It can break when WhatsApp changes, and automated accounts risk restrictions, so this is a personal-use prototype, not a business messaging product.
- Never commit `auth/` (your WhatsApp session), `.env`, chat exports or the `.db` file. `.gitignore` already excludes them.

## Known limits

- Retrieval loads one contact's embeddings and scores them by brute-force cosine similarity. That is fine for chat-sized histories; a vector index would be the next step for much larger ones.
- No rate limiting yet.
- SQLite and a single bridge process mean one WhatsApp account per deployment.
