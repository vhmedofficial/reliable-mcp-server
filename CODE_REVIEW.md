# Self Code Review — TechShop Read-Only MCP Server

This review evaluates the current implementation (`server.py`, `guardrails.py`, `seed_db.py`, `test_server.py`) for security, reliability, maintainability, and production readiness, and documents specific improvements for the next iteration.

---

## What Works Well
- **Defense-in-depth read-only access:** Enforced both by design (zero mutating tools exposed) and at the SQLite driver level via URI `?mode=ro` plus `PRAGMA query_only = ON`, verified by an automated write-rejection test.
- **Strict input validation:** Pydantic models enforce regex patterns (`PRODUCT_ID_PATTERN`), category allow-lists, numeric bounds, cross-field checks (`min_price <= max_price`), and control-character rejection before any SQL executes, while all queries remain parameterized.
- **Clean MCP stdio discipline:** Structured JSON logs write strictly to `stderr` and a rotating log file (`RotatingFileHandler`, 1 MB × 3 backups), keeping `stdout` completely clean for MCP JSON-RPC frames.
- **Consistent response & error contract:** Every tool returns a predictable `{ok, data, meta}` or `{ok, error}` envelope without leaking raw stack traces to the model.

---

## Concrete Issues Found & Planned Improvements

### 1. Security & Transport Hardening
- **No authentication on Streamable HTTP mode (`server.py`):** Running with `--http` exposes the MCP endpoint on `127.0.0.1:8000` without auth. **Improvement:** Require a Bearer token or OAuth 2.1 middleware before allowing non-localhost binding, and validate `Origin` headers to prevent DNS rebinding attacks.
- **Unescaped SQL `LIKE` wildcards (`server.py` → `search_products`):** User input is wrapped in `%{word}%` without escaping literal `%` or `_` characters. A query like `"___"` or `"%%%"` matches unrelated rows. **Improvement:** Escape `%`, `_`, and `\` using `ESCAPE '\'` and cap the maximum number of search tokens (e.g., max 6 words) so a 100-character string cannot generate 50 `AND` clauses.

### 2. Rate Limiting Architecture
- **Global in-memory limiter (`guardrails.py` → `SlidingWindowRateLimiter`):** The limiter shares one global counter across all callers and resets whenever the server restarts. **Improvement:** Key limits by client/session ID (and IP for HTTP transport), and back the limiter with Redis (or a token-bucket store) if running multiple worker processes.
- **Validation failures consume quota (`server.py` → `_execute_guarded`):** Rate limiting runs before Pydantic validation. While this protects against malformed-request floods, a client making an accidental typo loses quota. **Improvement:** Keep a strict outer rate limit for abuse protection, or apply separate buckets for valid queries vs. invalid requests.

### 3. Maintainability & Data Integrity
- **Hardcoded `ALLOWED_CATEGORIES` (`guardrails.py`):** Allowed categories are duplicated in Python instead of read from the database. Adding a new category in SQLite without updating `guardrails.py` will silently break filtering for that category. **Improvement:** Load distinct categories dynamically from SQLite on startup (with a short TTL cache) rather than hardcoding them.
- **Model-level validation error formatting (`server.py` → `_execute_guarded`):** When `@model_validator` fails (e.g., `min_price > max_price`), Pydantic's `err['loc']` tuple is empty, producing a leading colon in the response (`": Value error, min_price cannot be greater than max_price."`). **Improvement:** Omit the prefix when `loc` is empty so error messages format cleanly.
- **Per-call database connections (`guardrails.py` → `get_readonly_connection`):** Opening and closing a new SQLite connection on every tool call adds overhead under concurrency, and `LIKE '%word%'` triggers full table scans. **Improvement:** Use a lightweight read-only connection pool (or async `aiosqlite`) and add an SQLite **FTS5** virtual table for fast full-text product search as the catalog scales.

### 4. Observability & Testing
- **Missing request correlation IDs (`server.py`):** Logs record tool name, sanitized args, status, and latency, but lack a `request_id` / `session_id` to trace multi-step agent sessions across log lines. **Improvement:** Generate a UUID per tool invocation and include it in both the JSON log entry and `meta` response block, plus export basic counters/histograms (requests, error rate, p95 latency) for monitoring.
- **Stateful, non-isolated test script (`test_server.py`):** Tests currently run against the live `catalog.db`, append to the real `logs/mcp_server.log`, and rely on the accumulated call count from earlier tests to trigger the rate limiter. **Improvement:** Migrate to `pytest` + `pytest-asyncio` using `tmp_path` fixtures for isolated databases/log files, reset the rate limiter between tests, and add edge-case tests for missing DB files, wildcard inputs (`%`), and `NOT_FOUND` product IDs.

---

## Priority Roadmap
1. **Immediate (Low effort, high impact):** Fix empty-`loc` error formatting, escape `LIKE` wildcards, and migrate `test_server.py` to isolated `pytest` fixtures.
2. **Short-term:** Dynamically load categories from SQLite, add per-request correlation IDs, and introduce FTS5 indexing for product search.
3. **Production deployment:** Add Bearer/OAuth authentication for Streamable HTTP transport and move rate limiting to per-client Redis buckets.