from __future__ import annotations

import logging
import threading

from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple, Type, TypeVar
from zoneinfo import ZoneInfo

from .config import load_config
from .services.print_agent_config import (
    AgentConfig,
    ConfigError,
)
from .services.print_agent_lifecycle import (
    start_agent_thread as _start_agent_thread,
    stop_agent_thread as _stop_agent_thread,
)
from .services.print_agent_notifications import PrintAgentNotifier
from .services.print_agent_retry import retry_call
from .services.print_agent_storage import PrintAgentStorage
from .services.printing import CupsPrinter
from .services.runtime import BackgroundThreadRuntime, HeartbeatFileLock
from .allegro_token_refresher import token_refresher
from .workers import MessagingWorker, ReportWorker
from .metrics import (
    PRINT_AGENT_DOWNTIME_SECONDS,
    PRINT_AGENT_RETRIES_TOTAL,
)


T = TypeVar("T")


class LabelAgent:
    """Encapsulates the state and behaviour of the label printing agent."""

    def __init__(self, config: AgentConfig, settings_obj: Any):
        self.config = config
        self.settings = settings_obj
        # Z tym porownujemy ustawienia z bazy, patrz refresh_config().
        self._loaded_config = AgentConfig.from_settings(settings_obj)
        self.logger = logging.getLogger(__name__)
        self.last_order_data: Dict[str, Any] = {}
        self._thread_runtime = BackgroundThreadRuntime(
            name="LabelAgent",
            logger=self.logger,
        )
        self._agent_thread: Optional[threading.Thread] = None
        self._stop_event = self._thread_runtime.stop_event
        self._lock_handle = None
        self._heartbeat_lock = HeartbeatFileLock(
            lock_file_provider=lambda: self.config.lock_file,
            poll_interval_provider=lambda: self.config.poll_interval,
            logger=self.logger,
            stale_warning="Wyczyszczono porzuconą blokadę agenta drukowania",
        )
        self._workers: List = []
        self.notifier = PrintAgentNotifier(
            logger=self.logger,
            config_provider=lambda: self.config,
        )
        self.storage = PrintAgentStorage(
            logger=self.logger,
            now=lambda: datetime.now(),
            handle_readonly_error=self._handle_readonly_error,
        )
        self.printer = CupsPrinter.from_env(
            printer_name=config.printer_name,
            cups_server=config.cups_server,
            cups_port=config.cups_port,
        )
        self._configure_logging(initial=True)
        self._configure_db_engine()

    # ------------------------------------------------------------------
    # Configuration helpers
    # ------------------------------------------------------------------
    def _configure_logging(self, initial: bool = False) -> None:
        formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        root_logger = logging.getLogger()
        root_logger.setLevel(getattr(logging, self.config.log_level, logging.INFO))

        # Ensure we have a stream handler for console output.
        if not any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers):
            stream_handler = logging.StreamHandler()
            stream_handler.setFormatter(formatter)
            root_logger.addHandler(stream_handler)

        # Replace existing file handlers so updates to LOG_FILE take effect.
        file_handlers = [h for h in root_logger.handlers if isinstance(h, logging.FileHandler)]
        for handler in file_handlers:
            root_logger.removeHandler(handler)
            handler.close()
        file_handler = logging.FileHandler(self.config.log_file)
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)

        self.logger.setLevel(getattr(logging, self.config.log_level, logging.INFO))
        if initial:
            self.logger.debug("LabelAgent logging configured")

    def _configure_db_engine(self) -> None:
        from . import db

        db.configure_engine(self.config.db_file)

    @staticmethod
    def _is_readonly_error(exc: Exception) -> bool:
        return "readonly" in str(exc).lower() or "read-only" in str(exc).lower()

    def _handle_readonly_error(self, action: str, exc: Exception) -> bool:
        if self._is_readonly_error(exc):
            self.logger.warning(
                "Database is read-only; skipping %s: %s",
                action,
                exc,
            )
            return True
        return False

    def reload_config(self) -> None:
        """Wczytaj ustawienia z bazy i przebuduj to, co od nich zalezy."""
        previous_db_file = self._loaded_config.db_file
        self.settings = load_config()
        self.config = self._loaded_config = AgentConfig.from_settings(self.settings)
        self.printer = CupsPrinter.from_env(
            printer_name=self.config.printer_name,
            cups_server=self.config.cups_server,
            cups_port=self.config.cups_port,
        )
        self._configure_logging()
        if self.config.db_file != previous_db_file:
            self._configure_db_engine()

    def refresh_config(self) -> None:
        """Przejmij ustawienia zapisane w innym workerze (agent dziala tylko w jednym)."""
        self.settings = load_config()
        if AgentConfig.from_settings(self.settings) != self._loaded_config:
            self.logger.info("Ustawienia agenta zmienione - wczytuje od nowa")
            self.reload_config()

    # ------------------------------------------------------------------
    # Validation and persistence helpers
    # ------------------------------------------------------------------

    def _retry(
        self,
        func: Callable[..., T],
        *args: Any,
        stage: str,
        retry_exceptions: Tuple[Type[BaseException], ...] = (Exception,),
        max_attempts: int = 3,
        base_delay: float = 1.0,
        **kwargs: Any,
    ) -> T:
        return retry_call(
            func,
            *args,
            stage=stage,
            stop_event=self._stop_event,
            retry_metric=PRINT_AGENT_RETRIES_TOTAL,
            downtime_metric=PRINT_AGENT_DOWNTIME_SECONDS,
            logger=self.logger,
            retry_exceptions=retry_exceptions,
            max_attempts=max_attempts,
            base_delay=base_delay,
            **kwargs,
        )

    def validate_env(self) -> None:
        required = {
            "PAGE_ACCESS_TOKEN": self.config.page_access_token,
            "RECIPIENT_ID": self.config.recipient_id,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            self.logger.error(
                "Brak wymaganych zmiennych środowiskowych: %s", ", ".join(missing)
            )
            raise ConfigError("Missing environment variables: " + ", ".join(missing))

    def is_quiet_time(self) -> bool:
        now = datetime.now(ZoneInfo(self.config.timezone)).time()
        start = self.config.quiet_hours_start
        end = self.config.quiet_hours_end
        if start <= end:
            return start <= now < end
        return now >= start or now < end

    def start_agent_thread(self) -> bool:
        return _start_agent_thread(
            self,
            worker_factories=(MessagingWorker, ReportWorker),
        )

    def stop_agent_thread(self) -> None:
        _stop_agent_thread(self, token_refresher=token_refresher)


__all__ = ["LabelAgent"]
