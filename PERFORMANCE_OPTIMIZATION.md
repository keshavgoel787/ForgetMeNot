# Performance Notes

What the `/patient-fast/` endpoints do differently from `/patient/`, and what has
and hasn't been measured.

> **No end-to-end speedup has been measured yet.** Earlier versions of this file
> claimed "2-3x" or "3-5x faster" responses. Those figures came from single manual runs,
> and part of the overlap they credited didn't happen because of an event-loop bug
> (fixed, see below). Treat any speedup as unverified until it has been load-tested
> (see "How to measure").

---

## What is implemented

### 1. Memory cache (30-min TTL)
`api/cache_manager.py`. `/patient-fast/*` caches Snowflake memory results per
`(topic, patient_id)`, so repeat requests for a topic skip the vector search.
The cache is in-process: each server worker has its own copy, and it is lost on restart.

### 2. Intent-classification cache
`api/intent_classifier.py`. The Gemini intent classifier (temperature 0.3) caches
its parsed JSON result, keyed on the full prompt (transcription + topic). A request
hits the cache only when the transcription matches exactly, so expect hits from retries
and repeated phrasings, not from ordinary speech. Unparseable responses are never cached.

Narration and agent replies are **intentionally not cached**. They run at temperature
0.9 and are told not to repeat earlier responses, so a cache would defeat their design.

### 3. Overlapping blocking work
The Snowflake connector and the Gemini SDK are synchronous. The fast endpoints run
them in worker threads (`asyncio.to_thread` / `run_in_executor`) and await the threads
together:

- `/patient-fast/query-test`: intent classification ‖ narration
- `/patient-fast/query`: transcription ‖ memory fetch

This keeps the event loop free for other requests and lets the two calls overlap.
In an isolated repro with two 1s blocking calls, the paired step dropped from
2.01s to 1.01s once the classifier was actually offloaded. Before that fix, it was an
`async def` that never awaited, so `gather` ran the two calls one after the other.

### 4. Snowflake connection pool
`scripts/lib/snowflake_client.py`. `with SnowflakeClient() as client:` borrows a
connection from a small per-config pool and returns it at the end of the block.
Before this, every block opened a new connection, and `/patient/query` opened two
per request.

- Each borrower gets exclusive use of a connection, so cursors and sessions are never shared.
- Up to `SNOWFLAKE_POOL_MAX_IDLE` (default 4) idle connections are kept. Bursts open
  extra connections, which are closed on release.
- Idle connections are recycled after 15 min and any connection after 1 h,
  well inside Snowflake's 4 h idle-session timeout.
- A connection is discarded if a Snowflake error was raised inside the block.
- `client.connect()` / `client.close()` still give a dedicated, unpooled connection
  (used by the batch scripts).

---

## Cache endpoints

```bash
GET  /patient-fast/cache/stats                      # entry counts per cache
POST /patient-fast/cache/clear                      # clear everything
POST /patient-fast/cache/clear?cache_type=memories  # after uploading new memories
POST /patient-fast/cache/clear?cache_type=llm       # after changing the classifier prompt
```

Expired entries are dropped when they are next read. Nothing sweeps them in the
background, so the caches grow with the number of distinct keys until restart or a
manual clear. TTL: `CacheManager(ttl_minutes=30)` in `api/cache_manager.py`.

---

## Known gaps

- No load test or benchmark exists. The per-step timings printed in the logs
  (`⚡ Total time: ...`) are single-request wall-clock times.
- The caches are per-process and unbounded (see above).
- `/patient/*` and `/patient-fast/*` duplicate most of their logic.

## How to measure

Measure with real credentials, comparing the two endpoints under the same load
and with a cold cache for each run:

```bash
# e.g. with hey (https://github.com/rakyll/hey); 50 requests, concurrency 5
hey -n 50 -c 5 -m POST -T application/x-www-form-urlencoded \
  -d 'transcription=Show+me+disney+memories&topic=disney&patient_id=p1' \
  http://localhost:8000/patient-fast/query-test
```

Report p50/p95 latency for both endpoints, with cache hit/miss noted, before
quoting a speedup.
