"""Blokady stanow magazynowych na czas transakcji."""

from __future__ import annotations

from typing import Optional

from ..models.products import ProductSize


def lock_size(session, product_id, size) -> Optional[ProductSize]:
    """Rozmiar z biezacym stanem, zablokowany do konca transakcji."""
    return (
        session.query(ProductSize)
        .filter_by(product_id=product_id, size=size)
        .populate_existing()
        .with_for_update()
        .first()
    )


def lock_sizes(session, size_ids) -> None:
    """Zablokuj kilka rozmiarow zawsze w tej samej kolejnosci (bez zakleszczen)."""
    (
        session.query(ProductSize)
        .filter(ProductSize.id.in_(sorted(set(size_ids))))
        .order_by(ProductSize.id)
        .populate_existing()
        .with_for_update()
        .all()
    )


__all__ = ["lock_size", "lock_sizes"]
