from __future__ import annotations

import io
import logging
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Tuple

import pandas as pd
from pypdf import PdfReader
from sqlalchemy import func

from ..constants import (
    ALL_SIZES,
    normalize_product_title_fragment,
    normalize_size_token,
    resolve_product_alias,
)
from ..db import get_session
from ..models.products import Product, ProductSize, PurchaseBatch
from .catalog import (
    category_key,
    color_from_code,
    color_key,
    detect_category,
    detect_series,
    is_known_color,
    normalize_color,
    series_key,
    split_trailing_color,
)
from .stock_locks import lock_sizes
from .product_codes import find_size_by_code, learn_code
from .products import _clean_barcode, _to_decimal, _to_int, validate_ean

logger = logging.getLogger(__name__)


_BRANDS = {
    "truelove": "Truelove",
    "hexa": "Hexa",
    "julius-k9": "Julius-K9",
    "julius k9": "Julius-K9",
    "ruffwear": "Ruffwear",
    "hurtta": "Hurtta",
}


def parse_product_name_to_fields(name: str) -> Tuple[str | None, str, str | None]:
    """Kategoria, marka i seria z nazwy, np. ("Szelki", "Truelove", "Front Line Premium").

    Kategoria i seria to None, gdy ich nie rozpoznano.
    """
    name_lower = (name or "").lower()
    brand = next((brand for key, brand in _BRANDS.items() if key in name_lower), "Truelove")
    return detect_category(name) or None, brand, detect_series(name) or None


def _parse_simple_pdf(fh) -> pd.DataFrame:
    """Extract a simple table from a PDF invoice.

    The algorithm works by analysing text coordinates.
    """
    reader = PdfReader(fh)
    items = []
    for page in reader.pages:
        page_items = []

        def visitor(text, cm, tm, font_dict, font_size):
            txt = text.strip()
            if not txt:
                return
            x, y = tm[4], tm[5]
            page_items.append((x, y, txt))

        page.extract_text(visitor_text=visitor)
        items.extend(page_items)

    # group by y coordinate to lines
    lines_map: List[tuple[float, List[tuple[float, str]]]] = []
    for x, y, text in items:
        placed = False
        for idx, (ly, lst) in enumerate(lines_map):
            if abs(ly - y) < 5:
                lst.append((x, text))
                placed = True
                break
        if not placed:
            lines_map.append((y, [(x, text)]))

    # sort lines by y desc and text in each line by x
    sorted_lines = []
    for y, line in lines_map:
        line_sorted = sorted(line, key=lambda t: t[0])
        sorted_lines.append((y, line_sorted))
    sorted_lines.sort(key=lambda t: -t[0])

    # determine column x positions from first line with 4 items
    column_pos = None
    for _, line in sorted_lines:
        if len(line) >= 4:
            column_pos = [t[0] for t in line[:4]]
            break
    if not column_pos:
        # fallback to sorted unique x positions
        column_pos = sorted(
            {t[0] for _, line in sorted_lines for t in line}
        )[:4]

    rows = []
    for _, line in sorted_lines:
        cols: List[str] = ["", "", "", ""]
        for x, text in line:
            idx = min(
                range(len(column_pos)), key=lambda i: abs(column_pos[i] - x)
            )
            if cols[idx]:
                cols[idx] += f" {text}"
            else:
                cols[idx] = text
        if len(cols) < 4:
            continue
        try:
            qty = _to_int(cols[2])
            price = _to_decimal(cols[3])
        except ValueError:
            continue
        size = cols[1]
        if size not in ALL_SIZES:
            logger.warning(
                "Unexpected size '%s' in PDF row, skipping",
                size,
            )
            continue
        rows.append(
            {
                "Nazwa": cols[0],
                "Kolor": "",
                "Rozmiar": size,
                "Ilość": qty,
                "Cena": price,
                "Barcode": None,
            }
        )

    return pd.DataFrame(rows)


def _normalize_invoice_size(value: str) -> str:
    """Zwróć kanoniczny rozmiar (XXL→2XL) albo pusty string."""
    token = re.sub(r"[^A-Za-z0-9]", "", value or "").upper()
    return normalize_size_token(token) or ""


def _size_from_sku(sku: str) -> str:
    for part in reversed(re.split(r"[-_/]", sku or "")):
        size = _normalize_invoice_size(part)
        if size:
            return size
    return ""


def _color_from_sku(sku: str) -> str:
    parts = reversed(re.split(r"[-_/]", sku or ""))
    return next((color for part in parts if (color := color_from_code(part))), "")


def _parse_ksef_sku_map(lines: List[str]) -> Dict[int, Tuple[str, str]]:
    sku_map: Dict[int, Tuple[str, str]] = {}
    in_gtin_table = False
    for raw_line in lines:
        line = re.sub(r"\s+", " ", raw_line or "").strip()
        if not line:
            continue
        if line.startswith("Lp. GTIN"):
            in_gtin_table = True
            continue
        if not in_gtin_table or line.startswith("Wydruk pochodzi"):
            continue
        match = re.match(r"^(\d{1,3})\s+(\d{8,13})\s+(.+)$", line)
        if match:
            sku_map[int(match.group(1))] = (
                match.group(2).strip(),
                match.group(3).strip(),
            )
    return sku_map


def _parse_ksef_entries(lines: List[str]) -> List[str]:
    entries: List[str] = []
    current: List[str] = []
    in_products = False
    for raw_line in lines:
        line = re.sub(r"\s+", " ", raw_line or "").strip()
        if not line:
            continue
        if line == "Pozycje":
            in_products = True
            continue
        if line.startswith("Lp. GTIN"):
            break
        if not in_products:
            continue
        if line.startswith("Wydruk pochodzi"):
            continue
        if line.startswith(("Faktura wystawiona", "Lp. Nazwa", "podatku", "brutto")):
            continue
        if re.match(r"^\d{1,3}\s+", line):
            if current:
                entries.append(" ".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        entries.append(" ".join(current))
    return entries


def _parse_ksef_item(entry: str, sku_map: Dict[int, Tuple[str, str]]) -> Dict | None:
    match = re.match(
        r"^(?P<lp>\d{1,3})\s+"
        r"(?P<body>.+?)"
        r"(?P<unit_price>\d{1,6}\.\d{2})\s+"
        r"(?P<qty>\d+)\s+szt\s+"
        r"(?P<discount>\d{1,6}(?:\.\d{1,2})?)\s+23%\s+"
        r"(?P<total>\d{1,8}(?:\.\d{1,2})?)$",
        entry,
    )
    if not match:
        logger.warning("Nie rozpoznano pozycji KSeF: %s", entry)
        return None

    lp = int(match.group("lp"))
    barcode, sku = sku_map.get(lp, ("", ""))
    quantity = int(match.group("qty"))
    total = _to_decimal(match.group("total"))
    price = Decimal("0.00")
    if quantity > 0:
        price = (total / Decimal(quantity)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    name, color, size = ksef_name_color_size(match.group("body"), sku)
    return {
        "Nazwa": name,
        "Kolor": color,
        "Rozmiar": size,
        "Ilość": quantity,
        "Cena": float(price),
        "Barcode": barcode,
        "SKU": sku,
    }


def ksef_name_color_size(body: str, sku: str) -> Tuple[str, str, str]:
    """Nazwa, kolor i rozmiar z opisu "Smycz dla psa Truelove czarny> L"."""
    body = re.sub(r"\s+", " ", body).strip()
    size = _size_from_sku(sku)
    color = ""

    name_part = body
    if ">" in body:
        name_part, variant_part = body.rsplit(">", 1)
        variant_size = re.match(r"\s*([A-Za-z0-9]+)", variant_part or "")
        if variant_size:
            size = _normalize_invoice_size(variant_size.group(1)) or size
        _, variant_color = split_trailing_color(variant_part)
        color = variant_color

    name, trailing_color = split_trailing_color(name_part)
    color = trailing_color or color or _color_from_sku(sku)
    return name, color, size or "Uniwersalny"



def _parse_ksef_text(text: str) -> pd.DataFrame:
    lines = [line.strip() for line in (text or "").splitlines()]
    sku_map = _parse_ksef_sku_map(lines)
    rows, unread = [], []
    for entry in _parse_ksef_entries(lines):
        row = _parse_ksef_item(entry, sku_map)
        if row:
            rows.append(row)
        else:
            unread.append(entry)
    df = pd.DataFrame(rows)
    df.attrs["other_lines"] = unread
    return df


_TIPTOP_ENTRY_NUMBER = re.compile(r"^(\d{1,3})( ?)(?=[^\W\d_])")


def _split_tiptop_entries(lines: List[str]) -> List[str]:
    """Podziel tekst faktury na pozycje wedlug numerow na poczatku wierszy.

    Zaleznie od wersji pypdf numer jest sklejony z nazwa ("1Szelki") albo ma po
    sobie spacje. Ze spacja moze to byc tez zawiniety tekst ("60 cm"), wiec wtedy
    numer musi byc kolejny.
    """
    entries: List[List[str]] = [[]]
    last_number = 0
    for line in lines:
        match = _TIPTOP_ENTRY_NUMBER.match(line)
        if match and (not match.group(2) or int(match.group(1)) == last_number + 1):
            last_number = int(match.group(1))
            entries.append([])
        entries[-1].append(line)
    return ["\n".join(entry) for entry in entries]


_TIPTOP_SKU = re.compile(r"TL-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")
# "XL, czarny", "żółty, XL", "XXXL (60-65 cm)"
_TIPTOP_VARIANT = re.compile(
    r"Wariant:\s*([A-Za-z0-9żźćńółęąśŻŹĆŃÓŁĘĄŚ]+)"
    r"(?:\s*\(\d+-\d+\s*cm\))?"
    r"(?:,\s*([A-Za-z0-9żźćńółęąśŻŹĆŃÓŁĘĄŚ]+))?",
    re.IGNORECASE,
)
_TIPTOP_BARCODE = re.compile(r"Kod kreskowy:\s*(\d{8,13})")
# "2,000 szt." to dwie sztuki
_TIPTOP_QUANTITY = re.compile(r"(\d{1,3})[,.]\d{3}\s*szt\.?|(\d+)\s*szt\.?")
_DECIMAL_NUMBER = re.compile(r"(\d{1,6})[,.](\d{2})\b")


def _tiptop_variant(text: str, sku: str) -> Tuple[str, str]:
    """Rozmiar i kolor z wariantu; na fakturach bywaja w obu kolejnosciach."""
    match = _TIPTOP_VARIANT.search(text)
    if not match:
        return "", ""
    first, second = match.group(1), match.group(2) or ""
    if size := _normalize_invoice_size(first):
        return size, second
    if size := _normalize_invoice_size(second) or _size_from_sku(sku):
        return size, first
    return ("", first) if is_known_color(first) else (first, second)


def _split_color_from_name(name: str) -> Tuple[str, str]:
    """Kolor z konca nazwy, a gdy go tam nie ma, ostatni kolor w srodku."""
    rest, color = split_trailing_color(name)
    if color:
        return rest, color
    words = rest.split()
    for index in range(len(words) - 1, -1, -1):
        if is_known_color(words[index]):
            color = words.pop(index)
            break
    return " ".join(words), color


def _tiptop_price(text: str) -> float:
    """Cena brutto po rabacie: druga kwota za iloscia, za cena przed rabatem."""
    prices = [float(f"{whole}.{cents}") for whole, cents in _DECIMAL_NUMBER.findall(text)]
    return (prices[:2] or [0.0])[-1]


def _parse_tiptop_entry(entry: str) -> Dict | None:
    quantity_match = _TIPTOP_QUANTITY.search(entry)
    if not quantity_match:
        return None
    joined = entry.replace("\n", " ")
    sku_match = _TIPTOP_SKU.search(joined)
    sku = sku_match.group(0) if sku_match else ""
    size, color = _tiptop_variant(joined, sku)
    name = _TIPTOP_ENTRY_NUMBER.sub("", entry[: quantity_match.start()].strip())
    name = " ".join(name.split())
    if not color:
        name, color = _split_color_from_name(name)
    quantity = int(quantity_match.group(1) or quantity_match.group(2))
    if not name or quantity <= 0:
        return None
    # Ostatni kod jest kodem wariantu, wczesniejszy calego produktu.
    barcodes = _TIPTOP_BARCODE.findall(entry)
    return {
        "Nazwa": name,
        "Kolor": normalize_color(color).lower() if is_known_color(color) else color,
        "Rozmiar": size,
        "Ilość": quantity,
        "Cena": _tiptop_price(entry[quantity_match.end():]),
        "Barcode": barcodes[-1] if barcodes else "",
        "SKU": sku,
    }


def _parse_tiptop_invoice(fh) -> pd.DataFrame:
    """Faktura z programu TIP-TOP, zapisana jako PDF."""
    lines = [
        line.strip()
        for page in PdfReader(fh).pages
        for line in (page.extract_text() or "").splitlines()
    ]
    rows = [_parse_tiptop_entry(entry.strip()) for entry in _split_tiptop_entries(lines)]
    return pd.DataFrame([row for row in rows if row])


def _extract_invoice_metadata(text: str) -> Tuple[str, str, str | None]:
    """Extract invoice number, supplier and delivery date from PDF text."""
    invoice_number = None
    supplier = None
    delivery_date = None
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    for idx, line in enumerate(lines):
        if line == "Numer faktury" and idx + 1 < len(lines):
            next_line = lines[idx + 1]
            number_match = re.match(r"([A-Z]{1,10}\s+\d{4}/\d{2}/\d{6})", next_line)
            if number_match:
                invoice_number = number_match.group(1).strip()
        if line == "Sprzedawca":
            for supplier_line in lines[idx + 1 : idx + 8]:
                if supplier_line.startswith("Nazwa:"):
                    supplier = supplier_line.split(":", 1)[1].strip()
                    break
        if invoice_number and supplier:
            break

    delivery_match = re.search(
        r"Data dostawy:\s*(\d{4}-\d{2}-\d{2})",
        text,
        re.IGNORECASE,
    )
    if delivery_match:
        delivery_date = delivery_match.group(1)
    
    # Szukaj numeru faktury: "Faktura FS 2026/02/000006" lub "Faktura VAT 123/2026"
    invoice_match = re.search(r'Faktura\s+(?:FS|VAT)?\s*([A-Z0-9/-]+)', text, re.IGNORECASE)
    if not invoice_number and invoice_match:
        invoice_number = invoice_match.group(1).strip()
    
    # Szukaj dostawcy - TipTop format ma strukture:
    # "Sprzedawca\nNabywca / Platnik\nTIP-TOP Agnieszka Pawlicka\n..."
    # Czyli sprzedawca jest w trzeciej linii po "Sprzedawca"
    # Szukamy firmy przed NIP (format: "Nazwa firmy\nAdres\nKod Miasto\nNIP: xxx")
    
    # Proba 1: TipTop - szukaj nazwy przed pierwszym NIP
    tiptop_match = re.search(r'Nabywca[^\n]*\n([A-ZŻŹĆŃÓŁĘĄŚ][A-Za-zżźćńółęąśŻŹĆŃÓŁĘĄŚ\s\-]+?)(?:\n|Retriever)', text)
    if not supplier and tiptop_match:
        supplier = tiptop_match.group(1).strip()
    elif not supplier:
        # Proba 2: Standardowy format - po "Sprzedawca"
        supplier_match = re.search(r'Sprzedawca[\s\n]+([^\n]+?)(?:\n|ul\.|NIP)', text)
        if supplier_match:
            candidate = supplier_match.group(1).strip()
            # Ignoruj naglowki kolumn
            if candidate not in ('Nabywca / Platnik', 'Nabywca', 'Odbiorca'):
                supplier = candidate
    
    return invoice_number, supplier, delivery_date


def _parse_pdf(file) -> Tuple[pd.DataFrame, str, str, str | None]:
    """Parse PDF invoices in various formats.

    Returns:
        Tuple of (DataFrame, invoice_number, supplier, delivery_date)
    """
    data = file.read()
    file_obj = io.BytesIO(data)
    reader = PdfReader(io.BytesIO(data))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)

    # Wyciagnij metadane faktury
    invoice_number, supplier, delivery_date = _extract_invoice_metadata(text)

    file_obj.seek(0)
    if "Numer KSeF" in text or "Lp. GTIN Indeks" in text:
        df = _parse_ksef_text(text)
    elif "Kod kreskowy" in text:
        df = _parse_tiptop_invoice(file_obj)
    else:
        file_obj.seek(0)
        df = _parse_simple_pdf(file_obj)

    return df, invoice_number, supplier, delivery_date


def invoice_key(number: str) -> str:
    """Numer do porownan: PDF gubi przedrostek "FS", ktory jest w KSeF."""
    compact = re.sub(r"\s+", "", number or "").upper()
    return re.sub(r"^(FAKTURA|FS|FV|VAT)+(?=.*\d)", "", compact)


def _same_supplier(first: str | None, second: str | None) -> bool:
    """Ten sam numer u innego dostawcy to inna faktura. Porownuje pierwszy czlon nazwy."""
    names = [(name or "").casefold().split()[:1] for name in (first, second)]
    return not all(names) or names[0] == names[1]


class RepeatedPurchases:
    """Rozpoznaje linie zapisane przy poprzednim imporcie tej samej faktury.

    Liczy sztuki zapisane przed importem, a nie linie, wiec druga linia z tym samym
    produktem na jednej fakturze nadal wchodzi. Data i cena nie maja znaczenia, bo
    PDF i KSeF tej samej faktury moga sie nimi roznic. Bez numeru faktury
    powtorka to linia z ta sama data, iloscia i cena.
    """

    def __init__(
        self, db, invoice_number: str | None, delivery_date: str, supplier: str | None = None
    ):
        self.db = db
        self.delivery_date = delivery_date
        self.skipped = 0
        self._left: Dict[tuple, int] = {}
        from ..services.agent_state import write_state

        # Jeden import naraz, wiec podwojne klikniecie czeka na pierwszy zapis.
        write_state(db, "invoice_import", datetime.now().isoformat())
        self._numbers = {
            number
            for number, saved_supplier in db.query(
                PurchaseBatch.invoice_number, PurchaseBatch.supplier
            ).distinct()
            if invoice_number
            and invoice_key(number) == invoice_key(invoice_number)
            and _same_supplier(saved_supplier, supplier)
        }
        self._has_number = bool(invoice_number)

    def already_recorded(self, product_id: int, size: str, quantity: int, price) -> bool:
        key = (product_id, size) if self._has_number else (
            product_id, size, quantity, _to_decimal(price)
        )
        if key not in self._left:
            self._left[key] = self._recorded_units(*key)
        if self._left[key] <= 0:
            return False
        self._left[key] -= quantity
        self.skipped += 1
        return True

    def _recorded_units(self, product_id, size, quantity=None, price=None) -> int:
        batches = self.db.query(func.coalesce(func.sum(PurchaseBatch.quantity), 0)).filter_by(
            product_id=product_id, size=size
        )
        if self._has_number:
            return batches.filter(PurchaseBatch.invoice_number.in_(self._numbers)).scalar()
        return batches.filter_by(
            quantity=quantity, price=price, purchase_date=self.delivery_date, invoice_number=None
        ).scalar()


def _find_product(db, category, brand, series, color) -> Product | None:
    """Produkt z tymi samymi polami; "czarna" i "Czarny" to jeden kolor."""
    same_brand = db.query(Product).filter_by(brand=brand)
    exact = same_brand.filter_by(category=category, series=series, color=color).first()
    if exact or not category:
        return exact

    def key(product_category, product_series, product_color):
        return category_key(product_category), series_key(product_series), color_key(product_color)

    wanted = key(category, series, color)
    return next(
        (p for p in same_brand.order_by(Product.id) if key(p.category, p.series, p.color) == wanted),
        None,
    )


def _find_or_create_product(db, name, category, brand, series, color) -> Product:
    product = (
        _find_product(db, category, brand, series, color)
        or db.query(Product).filter(Product._name == name, Product.color == color).first()
    )
    if product:
        return product
    if category:
        product = Product(category=category, brand=brand, series=series, color=color)
    else:
        # Nieznany rodzaj produktu: zostaje nazwa z faktury.
        product = Product(_name=name, brand=brand, color=color)
    db.add(product)
    db.flush()
    return product


def _only_size(db, product_id: int) -> str:
    """Rozmiar dla linii bez rozmiaru: jedyny, jaki ma produkt, albo Uniwersalny."""
    sizes = db.query(ProductSize.size).filter_by(product_id=product_id).limit(2).all()
    return sizes[0][0] if len(sizes) == 1 else "Uniwersalny"


def _import_invoice_df(
    df: pd.DataFrame,
    invoice_number: str = None,
    supplier: str = None,
    delivery_date: str | None = None,
    db=None,
    repeats: RepeatedPurchases | None = None,
):
    """Record purchases using rows from a DataFrame.

    Args:
        df: DataFrame with columns: Nazwa, Kolor, Rozmiar, Ilość, Cena, Barcode
        invoice_number: Invoice/receipt number for tracking
        supplier: Supplier name
        delivery_date: Delivery date (YYYY-MM-DD), defaults to today

    Zwraca sztuki odjete od razu, bo sprzedano je przed wpisaniem dostawy.
    """
    from ..services.stock_shortage import settle_delivery
    from .product_short_names import size_short_name

    if db is None:
        # Cala faktura w jednej transakcji: blad jednej linii nie zostawia polowy.
        with get_session() as db:
            return _import_invoice_df(df, invoice_number, supplier, delivery_date, db, repeats)

    if not delivery_date:
        delivery_date = datetime.now().strftime('%Y-%m-%d')
    settled: Dict[str, int] = {}
    repeats = repeats or RepeatedPurchases(db, invoice_number, delivery_date, supplier)
    for _, row in df.iterrows():
        name = normalize_product_title_fragment(row.get("Nazwa", ""))
        name = resolve_product_alias(name)
        color = row.get("Kolor", "")
        size = row.get("Rozmiar")
        quantity = _to_int(row.get("Ilość", 0))
        price = _to_decimal(row.get("Cena", 0))
        barcode = _clean_barcode(row.get("Barcode"))
        
        # Walidacja EAN
        is_valid, error_msg = validate_ean(barcode)
        if not is_valid:
            logger.warning(f"Pomijam wiersz z niepoprawnym EAN: {error_msg}")
            logger.warning(f"  Produkt: {name}, Kolor: {color}, Rozmiar: {size}")
            continue
        
        # Parse name into structured fields
        category, brand, series = parse_product_name_to_fields(name)

        ps = None
        product = None
        if barcode:
            ps = find_size_by_code(db, barcode)
            if ps:
                product = ps.product
                size = ps.size

        product = product or _find_or_create_product(db, name, category, brand, series, color)

        size = size or _only_size(db, product.id)
        ps = (
            db.query(ProductSize)
            .filter_by(product_id=product.id, size=size)
            .first()
        )
        if not ps:
            ps = ProductSize(
                product_id=product.id,
                size=size,
                quantity=0,
                barcode=barcode,
            )
            db.add(ps)
        elif barcode and not ps.barcode:
            # Rozmiar znaleziony po nazwie: kolejnych kodow nie dopisujemy.
            learn_code(db, ps, barcode, source="invoice")

        if repeats.already_recorded(product.id, size, quantity, price):
            logger.info(
                "Pomijam zapisana wczesniej linie: product=%s size=%s qty=%s invoice=%s",
                product.id, size, quantity, invoice_number,
            )
            continue

        db.flush()
        lock_sizes(db, [ps.id])
        db.add(
            PurchaseBatch(
                product_id=product.id,
                size=size,
                quantity=quantity,
                price=price,
                purchase_date=delivery_date,
                barcode=barcode,
                invoice_number=invoice_number,
                supplier=supplier,
            )
        )
        ps.quantity += quantity
        # Podnies wartosc magazynu (srednia wazona) o wartosc dostawy.
        ps.stock_value = Decimal(str(ps.stock_value or 0)) + Decimal(quantity) * Decimal(str(price))
        taken = settle_delivery(db, ps, quantity)
        if taken:
            label = size_short_name(ps)
            settled[label] = settled.get(label, 0) + taken
    return settled


def import_invoice_rows(
    rows: List[Dict],
    invoice_number: str = None,
    supplier: str = None,
    delivery_date: str | None = None,
    db=None,
    repeats: RepeatedPurchases | None = None,
):
    """Record purchases from a list of row dictionaries.

    Args:
        rows: List of dicts with keys: Nazwa, Kolor, Rozmiar, Ilość, Cena, Barcode
        invoice_number: Invoice/receipt number for tracking
        supplier: Supplier name
        delivery_date: Delivery date (YYYY-MM-DD)
    """
    df = pd.DataFrame(rows)
    return _import_invoice_df(
        df,
        invoice_number=invoice_number,
        supplier=supplier,
        delivery_date=delivery_date,
        db=db,
        repeats=repeats,
    )


def import_invoice_file(file, invoice_number: str = None, supplier: str = None):
    """Parse uploaded invoice (Excel or PDF) and record purchases.

    Args:
        file: File object with filename attribute
        invoice_number: Optional override for invoice number
        supplier: Optional override for supplier name
    """
    filename = file.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower()
    delivery_date = None
    if ext in {"xlsx", "xls"}:
        df = pd.read_excel(file)
    elif ext == "pdf":
        df, pdf_invoice_number, pdf_supplier, delivery_date = _parse_pdf(file)
        # Użyj danych z PDF jeśli nie podano nadpisania
        if not invoice_number:
            invoice_number = pdf_invoice_number
        if not supplier:
            supplier = pdf_supplier
    else:
        raise ValueError("Nieobsługiwany format pliku")

    _import_invoice_df(
        df,
        invoice_number=invoice_number,
        supplier=supplier,
        delivery_date=delivery_date,
    )


__all__ = [
    "_parse_simple_pdf",
    "_parse_tiptop_invoice",
    "_parse_ksef_text",
    "_parse_pdf",
    "_import_invoice_df",
    "import_invoice_rows",
    "import_invoice_file",
]
