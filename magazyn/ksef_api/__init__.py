"""Odczyt faktur zakupowych z KSeF (Krajowy System e-Faktur)."""

from .client import KsefClient, KsefError

__all__ = ["KsefClient", "KsefError"]
