"""Faktura ustrukturyzowana FA(2)/FA(3) z KSeF jako wiersze importu dostawy."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree import ElementTree

from .invoice_import import ksef_name_color_size

_CENT = Decimal("0.01")
_PIECE_UNITS = ("szt", "kpl", "para", "op")


@dataclass
class KsefInvoice:
    number: str
    supplier: str
    issue_date: str
    total: Decimal
    rows: list[dict] = field(default_factory=list)
    # Linie, ktore nie sa towarem na stan, np. transport. Ekran pokazuje je osobno.
    other_lines: list[str] = field(default_factory=list)


def parse_ksef_xml(data: bytes) -> KsefInvoice:
    """``ValueError`` z powodem, gdy z faktury nie da sie zrobic dostawy."""
    if b"<!DOCTYPE" in data:
        raise ValueError("faktura zawiera niedozwolony DOCTYPE")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ValueError("KSeF zwrócił nieczytelny plik XML") from exc
    invoice = root.find("{*}Fa")
    if invoice is None:
        raise ValueError("to nie jest faktura w formacie FA")
    if _text(invoice, "KodWaluty") != "PLN":
        raise ValueError(f"faktura jest w walucie {_text(invoice, 'KodWaluty')}, a nie w PLN")
    if _text(invoice, "RodzajFaktury").startswith("KOR"):
        raise ValueError("to jest korekta, a nie dostawa")
    result = KsefInvoice(
        number=_text(invoice, "P_2"),
        supplier=_text(root, "Podmiot1/{*}DaneIdentyfikacyjne/{*}Nazwa"),
        issue_date=_text(invoice, "P_1"),
        total=_number(invoice, "P_15") or Decimal(0),
    )
    for line in invoice.findall("{*}FaWiersz"):
        row = _goods_row(line)
        if row:
            result.rows.append(row)
        else:
            result.other_lines.append(_describe(line))
    return result


def _goods_row(line) -> dict | None:
    quantity = _number(line, "P_8B")
    gtin, sku = _text(line, "GTIN"), _text(line, "Indeks")
    unit = _text(line, "P_8A").lower()
    is_goods = bool(gtin or sku) or unit.startswith(_PIECE_UNITS)
    if not is_goods or not quantity or quantity < 0 or quantity != int(quantity):
        return None
    name, color, size = ksef_name_color_size(_text(line, "P_7"), sku)
    total = _gross_total(line)
    price = (total / quantity).quantize(_CENT, ROUND_HALF_UP) if total is not None else 0
    return {
        "Nazwa": name,
        "Kolor": color,
        "Rozmiar": size,
        "Ilość": int(quantity),
        "Cena": float(price),
        # GTIN-14 to EAN-13 z zerem na poczatku.
        "Barcode": gtin[1:] if len(gtin) == 14 and gtin.startswith("0") else gtin,
        "SKU": sku,
        "uwaga": _doubt(gtin, total),
    }


def _doubt(gtin: str, total: Decimal | None) -> str:
    if total is None:
        return "Brak ceny na fakturze, wpisz ją"
    return "" if gtin else "Brak EAN na fakturze"


def _gross_total(line) -> Decimal | None:
    """Wartosc linii brutto po rabacie. Faktura moze byc w cenach netto."""
    gross = _number(line, "P_11A")
    if gross is not None:
        return gross
    net, rate = _number(line, "P_11"), _text(line, "P_12")
    if net is None:
        return None
    return net * (100 + Decimal(rate if rate.isdigit() else 0)) / 100


def _describe(line) -> str:
    amount = f"{_text(line, 'P_8B')} {_text(line, 'P_8A')}".strip()
    total = _gross_total(line)
    parts = [_text(line, "P_7") or "pozycja bez nazwy", amount]
    if total is not None:
        parts.append(f"{total.quantize(_CENT, ROUND_HALF_UP)} zł")
    return ", ".join(filter(None, parts))


def _text(node, path: str) -> str:
    return re.sub(r"\s+", " ", node.findtext("{*}" + path) or "").strip()


def _number(node, path: str) -> Decimal | None:
    try:
        return Decimal(_text(node, path))
    except InvalidOperation:
        return None


__all__ = ["KsefInvoice", "parse_ksef_xml"]
