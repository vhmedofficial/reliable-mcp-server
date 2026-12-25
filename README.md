# TechShop Reliable Read-Only MCP Server
![Reliability Checks](https://github.com/vhmedofficial/reliable-mcp-server/actions/workflows/test.yml/badge.svg)

A hardened, read-only **Model Context Protocol (MCP)** server wrapping a business product catalog in **SQLite**, built with the official **MCP Python SDK v2** (`MCPServer`). Designed with production reliability guardrails: strict **Pydantic input validation**, **sliding-window rate limiting**, **driver-level read-only database enforcement**, and **structured JSON logging**.

## Features & Reliability Controls
- **Read-Only Enforcement:** Exposes only read-only tools/resources and opens SQLite using URI `?mode=ro` plus `PRAGMA query_only = ON` so write statements fail at the database level.
- **Input Validation (`guardrails.py`):** Pydantic v2 schemas enforce regex validation on product IDs (`MCU-01`), category allow-lists, price bounds (`min_price <= max_price`), result limits (`1–50`), and control-character blocking.
- **Rate Limiting (`guardrails.py`):** Thread-safe sliding-window rate limiter (default: `10` requests / `60s`, configurable via `.env`) returning structured `RATE_LIMITED` errors with `retry_after_seconds`.
- **Structured JSON Logging (`guardrails.py`):** Writes single-line JSON audit logs (timestamp, tool, sanitized args, status, remaining quota, latency in ms) to `stderr` and a rotating file (`logs/mcp_server.log`)—never polluting MCP `stdout`.
- **Automated Verification (`test_server.py`):** End-to-end test suite using the official MCP `Client` verifying read-only blocking, all 5 tools, 1 resource, invalid input rejection, rate-limit enforcement, and JSON log output.
- **Self Code Review:** Detailed engineering review and improvement roadmap in [`CODE_REVIEW.md`](./CODE_REVIEW.md).

## Exposed MCP Surface
| Type | Name / URI | Description |
| :--- | :--- | :--- |
| Tool | `list_categories` | Lists all product categories with SKU and unit counts |
| Tool | `list_products` | Filters products by `category`, `min_price`, `max_price`, `in_stock_only`, and `limit` |
| Tool | `search_products` | Multi-word keyword search across ID, name, category, and description |
| Tool | `get_product_by_id` | Looks up exact pricing, stock, and warranty for a validated product ID |
| Tool | `get_inventory_summary` | Returns total SKUs, total stock units, out-of-stock count, inventory value, and average price |
| Resource | `catalog://schema` | Exposes table schema, allowed categories, and active rate-limit policy |

## Setup & Usage

### 1. Clone and Install
```bash
git clone [https://github.com/vhmedofficial/reliable-mcp-server.git](https://github.com/vhmedofficial/reliable-mcp-server.git)
cd reliable-mcp-server
python -m venv .venv
```

Activate the virtual environment:
- **Windows (PowerShell):** `.\.venv\Scripts\Activate.ps1`
- **macOS / Linux:** `source .venv/bin/activate`

Install dependencies:
```bash
pip install -r requirements.txt
```

### 2. Seed the Database & Run Reliability Tests
```bash
python seed_db.py
python test_server.py
```

### 3. Run the MCP Server
- **Standard MCP stdio transport (for Claude Desktop / MCP clients):**
  ```bash
  python server.py
  ```
- **Streamable HTTP transport (local testing on port 8000):**
  ```bash
  python server.py --http
  ```

## Configuration
Copy `.env.example` to `.env` to override defaults:
```env
CATALOG_DB_FILE=catalog.db
MCP_LOG_FILE=logs/mcp_server.log
MCP_LOG_LEVEL=INFO
RATE_LIMIT_MAX_REQUESTS=10
RATE_LIMIT_WINDOW_SECONDS=60
```

## Code Review
See [`CODE_REVIEW.md`](./CODE_REVIEW.md) for a full self-review covering security, rate limiting, maintainability, observability, and testing improvements.
