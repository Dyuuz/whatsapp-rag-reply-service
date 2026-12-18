# Commands

Run from `reply-service/`. Replace the example JID (`100000000000000@lid`) with the contact's real one.
JIDs come in the classic `<phone>@s.whatsapp.net` form or the newer opaque `<id>@lid` form; the bridge logs the JID of each incoming message.

## Run
```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

## Seed history
```bash
# one export (dry run first)
python seed_history.py --file exports/chat.txt --jid 100000000000000@lid --me "Alex" --dry-run
python seed_history.py --file exports/chat.txt --jid 100000000000000@lid --me "Alex" \
  --exclude "Thanks for your message"

# many exports: mapping.csv has lines "filename,jid[,me]"
python seed_batch.py --dir ./exports --mapping mapping.csv --me "Alex" --dry-run
python seed_batch.py --dir ./exports --mapping mapping.csv --me "Alex"
```

## Shared style pool
```bash
python build_generic_pool.py --dry-run
python build_generic_pool.py --limit-per-jid 50
```

## Backfill embeddings (old rows without a vector)
```bash
python backfill_embeddings.py
python backfill_embeddings.py --jid 100000000000000@lid
```

## Clean history
```bash
python clean_history.py --jid 100000000000000@lid --contains "Thanks for your message" --dry-run
python clean_history.py --contains "Thanks for your message"        # all contacts
python clean_history.py --jid 100000000000000@lid                   # wipe one contact
```

## Inspect (service running)
```bash
curl http://localhost:8000/health
curl -H "x-api-key: $WA_API_KEY" "http://localhost:8000/history/100000000000000@lid?limit=50"
curl -H "x-api-key: $WA_API_KEY" "http://localhost:8000/relevant/100000000000000@lid?query=concert+tickets&top_k=8"
```
