import asyncio
import json
import sqlite3
from typing import Any

from mcp import Client

from guardrails import get_readonly_connection
import server


def extract_payload(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


async def run_tests() -> None:
    print("=== 1. Read-Only Database Protection Check ===")
    with get_readonly_connection(server.DB_PATH) as conn:
        try:
            conn.execute("DELETE FROM products WHERE id = 'MCU-01'")
            raise AssertionError("Database allowed a write operation!")
        except sqlite3.OperationalError as exc:
            print(f"  [PASS] Write blocked by SQLite read-only mode: {exc}")

    async with Client(server.mcp) as client:
        print("\n=== 2. MCP Tool & Resource Discovery ===")
        tools = await client.list_tools()
        tool_names = [t.name for t in tools.tools]
        print(f"  [PASS] Discovered {len(tool_names)} tools: {tool_names}")

        resources = await client.list_resources()
        resource_uris = [str(r.uri) for r in resources.resources]
        print(f"  [PASS] Discovered {len(resource_uris)} resource(s): {resource_uris}")

        print("\n=== 3. Valid Business Queries ===")
        res_cats = extract_payload(await client.call_tool("list_categories", {}))
        assert res_cats["ok"] is True
        print(f"  [PASS] list_categories -> {len(res_cats['data']['categories'])} categories")

        res_under15 = extract_payload(
            await client.call_tool("list_products", {"max_price": 15, "in_stock_only": True})
        )
        assert res_under15["ok"] is True
        print(f"  [PASS] list_products(<= $15, in_stock) -> {res_under15['data']['count']} items")

        res_search = extract_payload(
            await client.call_tool("search_products", {"query": "HC-SR04 ultrasonic"})
        )
        assert res_search["ok"] is True and res_search["data"]["products"][0]["stock"] == 0
        print("  [PASS] search_products('HC-SR04 ultrasonic') -> found with stock=0")

        res_item = extract_payload(
            await client.call_tool("get_product_by_id", {"product_id": "mcu-01"})
        )
        assert res_item["ok"] is True and res_item["data"]["product"]["id"] == "MCU-01"
        print(f"  [PASS] get_product_by_id('mcu-01') -> {res_item['data']['product']['name']} (${res_item['data']['product']['price_usd']})")

        res_summary = extract_payload(await client.call_tool("get_inventory_summary", {}))
        assert res_summary["ok"] is True
        print(f"  [PASS] get_inventory_summary -> {res_summary['data']['summary']}")

        print("\n=== 4. Input Validation Guardrails ===")
        bad_id = extract_payload(
            await client.call_tool("get_product_by_id", {"product_id": "MCU-01; DROP TABLE products;--"})
        )
        assert bad_id["ok"] is False and bad_id["error"]["code"] == "VALIDATION_ERROR"
        print(f"  [PASS] Rejected SQLi-style product_id -> {bad_id['error']['details'][0]}")

        bad_range = extract_payload(
            await client.call_tool("list_products", {"min_price": 50, "max_price": 10})
        )
        assert bad_range["ok"] is False and bad_range["error"]["code"] == "VALIDATION_ERROR"
        print(f"  [PASS] Rejected min_price > max_price -> {bad_range['error']['details'][0]}")

        bad_cat = extract_payload(
            await client.call_tool("list_products", {"category": "Weapons"})
        )
        assert bad_cat["ok"] is False and bad_cat["error"]["code"] == "VALIDATION_ERROR"
        print(f"  [PASS] Rejected unknown category -> {bad_cat['error']['details'][0]}")

        print("\n=== 5. Rate Limiter Enforcement ===")
        # 8 calls already used above; fire additional calls to trigger limit (default 10/60s)
        rate_limited_hit = None
        for i in range(1, 10):
            r = extract_payload(await client.call_tool("list_categories", {}))
            if not r["ok"] and r["error"]["code"] == "RATE_LIMITED":
                rate_limited_hit = r["error"]
                break
        assert rate_limited_hit is not None, "Expected rate limiter to trigger!"
        print(
            f"  [PASS] Rate limiter triggered cleanly: {rate_limited_hit['message']} "
            f"(retry_after={rate_limited_hit['retry_after_seconds']}s)"
        )

    print("\n=== 6. Structured JSON Log Audit ===")
    log_lines = server.LOG_PATH.read_text(encoding="utf-8").strip().splitlines()
    parsed = [json.loads(line) for line in log_lines]
    statuses = {entry.get("status") for entry in parsed if entry.get("event") == "tool_call"}
    assert {"ok", "validation_error", "rate_limited"}.issubset(statuses)
    print(f"  [PASS] Verified {len(parsed)} structured JSON log entries in {server.LOG_PATH.name}")
    print(f"  [PASS] Logged statuses observed: {sorted(statuses)}")
    print("\nALL RELIABILITY CHECKS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_tests())