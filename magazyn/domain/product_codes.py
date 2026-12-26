"""Kody kreskowe rozmiarow: kod glowny i dowolna liczba kodow dodatkowych.

Kod glowny zostaje w ``ProductSize.barcode`` (jest tez SKU w sklepie Woo),
pozostale sa w ``ProductSizeCode``. Kazde wyszukiwanie po kodzie ma isc
przez ten modul, zeby widzialo oba miejsca. Jeden kod wskazuje jeden rozmiar.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional

from ..models.products import CodeConflictError, ProductSize, ProductSizeCode

logger = logging.getLogger(__name__)


def clean_code(value) -> str:
    return str(value or "").strip()


def _variants(code: str) -> list[str]:
    """UPC-A (12 cyfr) i EAN-13 z zerem na poczatku to ten sam kod."""
    if code.isdigit() and len(code) == 12:
        return [code, f"0{code}"]
    if code.isdigit() and len(code) == 13 and code.startswith("0"):
        return [code, code[1:]]
    return [code]


def find_size_by_code(db, code) -> Optional[ProductSize]:
    """Rozmiar o podanym kodzie glownym albo dodatkowym."""
    wanted = clean_code(code)
    if not wanted:
        return None
    variants = _variants(wanted)
    primary = db.query(ProductSize).filter(ProductSize.barcode.in_(variants)).first()
    if primary is not None:
        return primary
    return (
        db.query(ProductSize)
        .join(ProductSizeCode, ProductSizeCode.product_size_id == ProductSize.id)
        .filter(ProductSizeCode.code.in_(variants))
        .first()
    )


def extra_codes(db, size_ids: Optional[Iterable[int]] = None) -> dict[str, int]:
    """Slownik kod dodatkowy -> id rozmiaru."""
    query = db.query(ProductSizeCode.code, ProductSizeCode.product_size_id)
    if size_ids is not None:
        query = query.filter(ProductSizeCode.product_size_id.in_(list(size_ids)))
    return {code: size_id for code, size_id in query.all()}


def add_code(db, product_size: ProductSize, code, *, source: str) -> bool:
    """Dopisz kod do rozmiaru. False, gdy juz go ma.

    Rzuca ``CodeConflictError``, gdy kod nalezy do innego rozmiaru.
    """
    from .products import validate_ean

    wanted = clean_code(code)
    if not wanted:
        raise ValueError("Podaj kod kreskowy.")
    # Katalog Allegro podaje tez kody UPC-A (12 cyfr).
    valid, error = validate_ean(f"0{wanted}" if len(wanted) == 12 else wanted)
    if not valid:
        raise ValueError(error)
    owner = find_size_by_code(db, wanted)
    if owner is not None:
        if owner.id == product_size.id:
            return False
        raise CodeConflictError(wanted, owner.id)
    db.add(
        ProductSizeCode(
            product_size_id=product_size.id,
            code=wanted,
            source=source,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
    )
    db.flush()
    logger.info("Dopisano kod %s do product_size=%s (%s)", wanted, product_size.id, source)
    return True


def learn_code(db, product_size: ProductSize, code, *, source: str) -> None:
    """Zapamietaj kod z dostawy: jako glowny, gdy go brak, inaczej dodatkowy.

    Konflikt nie przerywa przyjecia dostawy, zostaje ostrzezenie w logu.
    """
    wanted = clean_code(code)
    if not wanted:
        return
    owner = find_size_by_code(db, wanted)
    if owner is not None:
        if owner.id != product_size.id:
            logger.warning(
                "Nie wpisano kodu %s na product_size=%s - kod jest juz na id=%s",
                wanted,
                product_size.id,
                owner.id,
            )
        return
    if not product_size.barcode:
        product_size.barcode = wanted
        db.flush()
        return
    try:
        add_code(db, product_size, wanted, source=source)
    except ValueError as exc:
        logger.warning("Nie wpisano kodu %s na product_size=%s: %s", wanted, product_size.id, exc)


__all__ = [
    "CodeConflictError",
    "add_code",
    "clean_code",
    "extra_codes",
    "find_size_by_code",
    "learn_code",
]
