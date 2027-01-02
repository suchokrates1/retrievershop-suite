"""Konfiguracja i czyste helpery agenta drukowania."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import time as dt_time
from typing import Any, Optional

from ..config import settings


class ConfigError(Exception):
    """Raised when required configuration is missing."""


def parse_time_str(value: str) -> dt_time:
    """Return time from ``HH:MM`` or raise ``ValueError``."""
    try:
        return dt_time.fromisoformat(value)
    except ValueError as exc:  # pragma: no cover - defensive
        raise ValueError(f"Invalid time value: {value}") from exc


@dataclass
class AgentConfig:
    page_access_token: str
    recipient_id: str
    printer_name: str
    cups_server: Optional[str]
    cups_port: Optional[int]
    poll_interval: int
    quiet_hours_start: dt_time
    quiet_hours_end: dt_time
    timezone: str
    printed_expiry_days: int
    enable_weekly_reports: bool
    enable_monthly_reports: bool
    log_level: str
    log_file: str
    db_file: str
    lock_file: str
    base_url: str = ""
    api_rate_limit_calls: int = 60
    api_rate_limit_period: float = 60.0

    @classmethod
    def from_settings(cls, cfg: Any) -> "AgentConfig":
        log_file = cfg.LOG_FILE
        lock_file = os.getenv(
            "AGENT_LOCK_FILE",
            os.path.join(os.path.dirname(log_file), "agent.lock"),
        )
        return cls(
            page_access_token=cfg.PAGE_ACCESS_TOKEN,
            recipient_id=cfg.RECIPIENT_ID,
            printer_name=cfg.PRINTER_NAME,
            cups_server=cfg.CUPS_SERVER,
            cups_port=int(cfg.CUPS_PORT) if cfg.CUPS_PORT else None,
            poll_interval=int(cfg.POLL_INTERVAL),
            quiet_hours_start=parse_time_str(cfg.QUIET_HOURS_START),
            quiet_hours_end=parse_time_str(cfg.QUIET_HOURS_END),
            timezone=cfg.TIMEZONE,
            printed_expiry_days=cfg.PRINTED_EXPIRY_DAYS,
            enable_weekly_reports=cfg.ENABLE_WEEKLY_REPORTS,
            enable_monthly_reports=cfg.ENABLE_MONTHLY_REPORTS,
            log_level=cfg.LOG_LEVEL,
            log_file=log_file,
            db_file=getattr(cfg, "DB_PATH", settings.DB_PATH),
            lock_file=lock_file,
            api_rate_limit_calls=int(cfg.API_RATE_LIMIT_CALLS),
            api_rate_limit_period=float(cfg.API_RATE_LIMIT_PERIOD),
        )

    def with_updates(self, **kwargs: Any) -> "AgentConfig":
        return replace(self, **kwargs)


__all__ = [
    "AgentConfig",
    "ConfigError",
    "parse_time_str",
]