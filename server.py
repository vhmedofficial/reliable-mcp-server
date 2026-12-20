import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Optional

from dotenv import load_dotenv
from mcp.server import MCPServer
from pydantic import ValidationError

from guardrails import (
    ALLOWED_CATEGORIES,
    GetProductInput,
    ListProductsInput,
    SearchProductsInput,
    SlidingWindowRateLimiter,
    get_readonly_connection,
    setup_logger,
)

load_dotenv(override=True)

BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / os.getenv("CATALOG_DB_FILE", "catalog.db")
LOG_PATH = BASE_DIR / os.getenv("MCP_LOG_FILE", "logs/mcp_server.log")
LOG_LEVEL = os.getenv("MCP_LOG_LEVEL", "INFO")
RATE_LIMIT_MAX = int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "10"))
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60"))

logger = setup_logger(LOG_PATH, LOG_LEVEL)
rate_limiter = SlidingWindowRateLimiter(
    max_requests=RATE_LIMIT_MAX,
    window_seconds=RATE_LIMIT_WINDOW,
)

mcp = MCPServer("techshop-readonly-catalog")


def _sanitize_args(args: dict[str, Any]) -> dict[str, Any]:
    """Truncate overly long strings before writing arguments to audit logs."""
    clean: dict[str, Any] = {}
    for k, v in args.items():
        if isinstance(v, str) and len(v) > 120:
            clean[k] = v[:120] + "...[truncated]"
        else:
            clean[k] = v
    return clean


def _execute_guarded(
    tool_name: str,
    raw_args: dict[str, Any],
    handler: Callable[[], tuple[Any, int]],
) -> dict[str, Any]:
    """Enforce rate limiting, timing, error normalization, and structured JSON logging."""
    started = time.perf_counter()
    safe_args = _sanitize_args(raw_args)

    allowed, remaining, retry_after = rate_limiter.check_and_record()
    if not allowed:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.warning(
            "Tool call rejected by rate limiter",
            extra={
                "structured": {
                    "event": "tool_call",
                    "tool": tool_name,
                    "status": "rate_limited",
                    "args": safe_args,
                    "retry_after_seconds": retry_after,
                    "latency_ms": latency_ms,
                }
            },
        )
        return {
            "ok": False,
            "error": {
                "code": "RATE_LIMITED",
                "message": f"Rate limit exceeded ({RATE_LIMIT_MAX} requests per {RATE_LIMIT_WINDOW}s).",
                "retry_after_seconds": retry_after,
            },
        }

    try:
        data, result_count = handler()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "Tool call succeeded",
            extra={
                "structured": {
                    "event": "tool_call",
                    "tool": tool_name,
                    "status": "ok",
                    "args": safe_args,
                    "result_count": result_count,
                    "rate_limit_remaining": remaining,
                    "latency_ms": latency_ms,
                }
            },
        )
        return {
            "ok": True,
            "data": data,
            "meta": {
                "read_only": True,
                "rate_limit_remaining": remaining,
                "latency_ms": latency_ms,
            },
        }
    except ValidationError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        details = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in exc.errors()]
        logger.warning(
            "Tool call failed input validation",
            extra={
                "structured": {
                    "event": "tool_call",
                    "tool": tool_name,
                    "status": "validation_error",
                    "args": safe_args,
                    "details": details,
                    "latency_ms": latency_ms,
                }
            },
        )
        return {
            "ok": False,
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid input parameters.",
                "details": details,
            },
        }
    except LookupError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "Requested record not found",
            extra={
                "structured": {
                    "event": "tool_call",
                    "tool": tool_name,
                    "status": "not_found",
                    "args": safe_args,
                    "latency_ms": latency_ms,
                }
            },
        )
        return {
            "ok": False,
            "error": {
                "code": "NOT_FOUND",
                "message": str(exc),
            },
        }
    except Exception:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.exception(
            "Unexpected database or runtime error",
            extra={
                "structured": {
                    "event": "tool_call",
                    "tool": tool_name,
                    "status": "internal_error",
                    "args": safe_args,
                    "latency_ms": latency_ms,
                }
            },
        )
        return {
            "ok": False,
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "An internal error occurred while querying the read-only catalog.",
            },
        }


@mcp.tool()
def list_categories() -> dict[str, Any]:
    """List all product categories in the catalog along with item and stock counts."""

    def _run() -> tuple[Any, int]:
        with get_readonly_connection(DB_PATH) as conn:
            rows = conn.execute(
                """
                SELECT category, COUNT(*) AS product_count, SUM(stock) AS total_units
                FROM products
                GROUP BY category
                ORDER BY category ASC
                """
            ).fetchall()
        categories = [dict(row) for row in rows]
        return {"categories": categories}, len(categories)

    return _execute_guarded("list_categories", {}, _run)


@mcp.tool()
def list_products(
    category: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    in_stock_only: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """List products with validated filtering by category, price range, and stock status."""
    raw_args = {
        "category": category,
        "min_price": min_price,
        "max_price": max_price,
        "in_stock_only": in_stock_only,
        "limit": limit,
    }

    def _run() -> tuple[Any, int]:
        validated = ListProductsInput(**raw_args)
        clauses: list[str] = []
        params: list[Any] = []

        if validated.category is not None:
            clauses.append("category = ?")
            params.append(validated.category)
        if validated.min_price is not None:
            clauses.append("price_usd >= ?")
            params.append(validated.min_price)
        if validated.max_price is not None:
            clauses.append("price_usd <= ?")
            params.append(validated.max_price)
        if validated.in_stock_only:
            clauses.append("stock > 0")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, name, category, price_usd, stock, warranty_months, description
            FROM products
            {where_sql}
            ORDER BY price_usd ASC
            LIMIT ?
        """
        params.append(validated.limit)

        with get_readonly_connection(DB_PATH) as conn:
            rows = conn.execute(sql, params).fetchall()
        products = [dict(row) for row in rows]
        return {"count": len(products), "products": products}, len(products)

    return _execute_guarded("list_products", raw_args, _run)


@mcp.tool()
def search_products(query: str, limit: int = 20) -> dict[str, Any]:
    """Search the catalog using multi-word keyword matching across ID, name, category, and description."""
    raw_args = {"query": query, "limit": limit}

    def _run() -> tuple[Any, int]:
        validated = SearchProductsInput(**raw_args)
        words = validated.query.lower().split()
        clauses = [
            "(LOWER(id) LIKE ? OR LOWER(name) LIKE ? OR LOWER(category) LIKE ? OR LOWER(description) LIKE ?)"
            for _ in words
        ]
        params: list[Any] = []
        for word in words:
            pattern = f"%{word}%"
            params.extend([pattern, pattern, pattern, pattern])

        sql = f"""
            SELECT id, name, category, price_usd, stock, warranty_months, description
            FROM products
            WHERE {' AND '.join(clauses)}
            ORDER BY id ASC
            LIMIT ?
        """
        params.append(validated.limit)

        with get_readonly_connection(DB_PATH) as conn:
            rows = conn.execute(sql, params).fetchall()
        products = [dict(row) for row in rows]
        return {"query": validated.query, "count": len(products), "products": products}, len(products)

    return _execute_guarded("search_products", raw_args, _run)


@mcp.tool()
def get_product_by_id(product_id: str) -> dict[str, Any]:
    """Fetch exact price, stock, warranty, and description for a validated product ID (e.g., MCU-01)."""
    raw_args = {"product_id": product_id}

    def _run() -> tuple[Any, int]:
        validated = GetProductInput(**raw_args)
        with get_readonly_connection(DB_PATH) as conn:
            row = conn.execute(
                """
                SELECT id, name, category, price_usd, stock, warranty_months, description
                FROM products
                WHERE id = ?
                """,
                (validated.product_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Product '{validated.product_id}' was not found.")
        return {"product": dict(row)}, 1

    return _execute_guarded("get_product_by_id", raw_args, _run)


@mcp.tool()
def get_inventory_summary() -> dict[str, Any]:
    """Return high-level read-only business inventory metrics across the entire catalog."""

    def _run() -> tuple[Any, int]:
        with get_readonly_connection(DB_PATH) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_skus,
                    COALESCE(SUM(stock), 0) AS total_units_in_stock,
                    SUM(CASE WHEN stock = 0 THEN 1 ELSE 0 END) AS out_of_stock_skus,
                    ROUND(COALESCE(SUM(price_usd * stock), 0), 2) AS total_inventory_value_usd,
                    ROUND(COALESCE(AVG(price_usd), 0), 2) AS avg_unit_price_usd
                FROM products
                """
            ).fetchone()
        return {"summary": dict(row)}, 1

    return _execute_guarded("get_inventory_summary", {}, _run)


@mcp.resource("catalog://schema")
def catalog_schema() -> str:
    """Expose the read-only catalog schema and active server guardrails."""
    return (
        "TechShop Read-Only Product Catalog (SQLite mode=ro, PRAGMA query_only=ON)\n"
        "Table: products(id TEXT PK, name TEXT, category TEXT, price_usd REAL, "
        "stock INTEGER, warranty_months INTEGER, description TEXT)\n"
        f"Allowed Categories: {', '.join(sorted(ALLOWED_CATEGORIES))}\n"
        f"Rate Limit: {RATE_LIMIT_MAX} requests per {RATE_LIMIT_WINDOW} seconds"
    )


if __name__ == "__main__":
    logger.info(
        "Starting TechShop Read-Only MCP Server",
        extra={
            "structured": {
                "event": "server_start",
                "db_file": DB_PATH.name,
                "rate_limit_max": RATE_LIMIT_MAX,
                "rate_limit_window_seconds": RATE_LIMIT_WINDOW,
            }
        },
    )
    if "--http" in sys.argv:
        mcp.run(transport="streamable-http", host="127.0.0.1", port=8000)
    else:
        mcp.run()