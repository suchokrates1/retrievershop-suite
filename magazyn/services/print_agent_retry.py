"""Ponawianie prob dla agenta drukowania."""

from __future__ import annotations

from typing import Any, Callable, Tuple, Type, TypeVar

from .print_agent_errors import ShipmentExpiredError

T = TypeVar("T")


def retry_call(
    func: Callable[..., T],
    *args: Any,
    stage: str,
    stop_event,
    retry_metric,
    downtime_metric,
    logger,
    retry_exceptions: Tuple[Type[BaseException], ...] = (Exception,),
    max_attempts: int = 3,
    base_delay: float = 1.0,
    **kwargs: Any,
) -> T:
    """Wykonaj funkcje z exponential backoff i metrykami agenta."""
    attempts = 0
    while True:
        try:
            return func(*args, **kwargs)
        except ShipmentExpiredError:
            raise
        except retry_exceptions as exc:
            attempts += 1
            if attempts >= max_attempts or stop_event.is_set():
                raise
            delay = base_delay * (2 ** (attempts - 1))
            logger.warning(
                "%s failed (%s). Retrying in %.1fs (attempt %s/%s)",
                stage,
                exc,
                delay,
                attempts + 1,
                max_attempts,
            )
            retry_metric.inc()
            downtime_metric.inc(delay)
            if stop_event.wait(delay):
                raise


__all__ = ["retry_call"]
