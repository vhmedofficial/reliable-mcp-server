from collections import deque
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

ALLOWED_CATEGORIES = {
    "Microcontrollers",
    "Single Board Computers",
    "Sensors",
    "Motors",
    "Power",
}
PRODUCT_ID_PATTERN = re.compile(r"^[A-Z]{2,5}-\d{2,4}$")
CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x1f\x7f]")


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line JSON for machine-readable auditing."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "structured", None)
        if isinstance(extra_fields, dict):
            payload.update(extra_fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logger(log_file: Path, level: str = "INFO") -> logging.Logger:
    """Configure structured JSON logging to stderr and a rotating file (never stdout)."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("reliable_mcp_server")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = JsonLogFormatter()

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,  # 1 MB per file
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    logger.addHandler(stderr_handler)
    logger.addHandler(file_handler)
    return logger


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self, max_requests: int = 10, window_seconds: int = 60) -> None:
        if max_requests <= 0 or window_seconds <= 0:
            raise ValueError("max_requests and window_seconds must be positive integers.")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._timestamps: deque[float] = deque()
        self._lock = threading.Lock()

    def check_and_record(self) -> tuple[bool, int, float]:
        """Return (allowed, remaining_quota, retry_after_seconds)."""
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            while self._timestamps and self._timestamps[0] <= cutoff:
                self._timestamps.popleft()

            if len(self._timestamps) >= self.max_requests:
                retry_after = max(0.1, round(self.window_seconds - (now - self._timestamps[0]), 2))
                return False, 0, retry_after

            self._timestamps.append(now)
            remaining = self.max_requests - len(self._timestamps)
            return True, remaining, 0.0

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()


class ListProductsInput(BaseModel):
    category: Optional[str] = Field(default=None, max_length=60)
    min_price: Optional[float] = Field(default=None, ge=0.0, le=100_000.0)
    max_price: Optional[float] = Field(default=None, ge=0.0, le=100_000.0)
    in_stock_only: bool = False
    limit: int = Field(default=20, ge=1, le=50)

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        for allowed in ALLOWED_CATEGORIES:
            if cleaned.lower() == allowed.lower():
                return allowed
        allowed_list = ", ".join(sorted(ALLOWED_CATEGORIES))
        raise ValueError(f"Unknown category '{cleaned}'. Allowed categories: {allowed_list}.")

    @model_validator(mode="after")
    def validate_price_range(self) -> "ListProductsInput":
        if self.min_price is not None and self.max_price is not None:
            if self.min_price > self.max_price:
                raise ValueError("min_price cannot be greater than max_price.")
        return self


class SearchProductsInput(BaseModel):
    query: str = Field(..., min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=50)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Search query cannot be blank.")
        if CONTROL_CHAR_PATTERN.search(cleaned):
            raise ValueError("Search query contains disallowed control characters.")
        return cleaned


class GetProductInput(BaseModel):
    product_id: str = Field(..., min_length=4, max_length=12)

    @field_validator("product_id")
    @classmethod
    def validate_product_id(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not PRODUCT_ID_PATTERN.match(cleaned):
            raise ValueError("product_id must match pattern like 'MCU-01' or 'PWR-02'.")
        return cleaned


def get_readonly_connection(db_path: Path) -> sqlite3.Connection:
    """Open SQLite in strict read-only URI mode with query_only pragma enabled."""
    if not db_path.exists():
        raise FileNotFoundError(
            f"Database '{db_path.name}' not found. Run 'python seed_db.py' first."
        )
    readonly_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(readonly_uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON;")
    return conn