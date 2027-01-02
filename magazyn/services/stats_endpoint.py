"""Wspolna obsluga endpointu statystyk: filtry, cache, telemetria i odpowiedz."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from functools import wraps

from flask import jsonify, request

from .stats_runtime import cache_get, cache_set, record_telemetry, telemetry_stats
from .stats_support import build_cache_key, format_filters, json_error, parse_filters

EXPORT_FORMATS = {"csv", "xlsx"}


def cached_stats(name: str, *, sources: list[str], confidence: str = "medium", export: bool = False):
    """Endpoint liczony funkcja ``build(filters)``, ktora zwraca tylko dane.

    Inny wynik niz slownik (blad, plik eksportu) idzie do klienta bez zmian i nie
    trafia do cache. Z ``export`` funkcja dostaje tez ``export_format``.
    """

    def decorate(build):
        @wraps(build)
        def endpoint():
            started_at = time.perf_counter()
            filters, error = parse_filters()
            if error:
                return error
            export_format = ""
            if export:
                export_format = (request.args.get("format") or "").strip().lower()
                if export_format and export_format not in EXPORT_FORMATS:
                    return json_error(
                        "INVALID_EXPORT_FORMAT", "Dozwolone formaty eksportu: csv, xlsx"
                    )

            cache_key = f"{name}|{build_cache_key(filters)}"
            data = None if export_format else cache_get(cache_key)
            cache_state = "miss" if data is None else "hit"
            if data is None:
                data = build(filters, export_format=export_format) if export else build(filters)
                if not isinstance(data, dict):
                    return data
                cache_set(cache_key, data)

            response_ms = record_telemetry(name, cache_state, started_at)
            return jsonify(
                {
                    "ok": True,
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "filters": format_filters(filters),
                    "data": data,
                    "meta": {
                        "confidence": confidence,
                        "sources": sources,
                        "cache": cache_state,
                        "telemetry": telemetry_stats(name, response_ms),
                    },
                    "errors": [],
                }
            )

        return endpoint

    return decorate


__all__ = ["cached_stats"]
