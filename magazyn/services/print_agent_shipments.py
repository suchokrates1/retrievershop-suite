"""Helpery budowania przesylek Allegro dla agenta drukowania."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

from .print_agent_config import calculate_cod_amount, is_cod_order

MAX_PICKUP_STREET_LENGTH = 35

# Przedrostki typu ulicy — zdejmowane tylko gdy calosc nie miesci sie w limicie.
_STREET_TYPE_PREFIXES = frozenset(
    {
        "ul",
        "al",
        "pl",
        "os",
        "aleja",
        "aleje",
        "plac",
        "osiedle",
        "rondo",
        "skwer",
        "park",
        "rynek",
        "bulw",
        "bulwar",
    }
)

# Tytuly, stopnie i godnosci z poczatku polskich nazw ulic (TERYT ULIC + katalog ulic).
# Porownanie bez wzgledu na wielkosc liter i koncowa kropke: "prof.", "Prof", "PROF.".
_STREET_TITLE_TOKENS = frozenset(
    {
        "gen",
        "plk",
        "płk",
        "pplk",
        "ppłk",
        "mjr",
        "mjra",
        "kpt",
        "por",
        "ppor",
        "p.por",
        "marsz",
        "adm",
        "kadm",
        "kmdr",
        "kmdra",
        "rtm",
        "rotm",
        "hetm",
        "kpr",
        "plut",
        "wachm",
        "chor",
        "pchor",
        "sierz",
        "sierż",
        "hm",
        "phm",
        "dh",
        "pil",
        "bryg",
        "dyw",
        "dypl",
        "broni",
        "general",
        "generał",
        "generala",
        "generała",
        "generalow",
        "generałów",
        "pulkownik",
        "pułkownik",
        "pulkownika",
        "pułkownika",
        "podpulkownik",
        "podpułkownik",
        "podpulkownika",
        "podpułkownika",
        "major",
        "majora",
        "kapitan",
        "kapitana",
        "porucznik",
        "porucznika",
        "podporucznik",
        "podporucznika",
        "marszalek",
        "marszałek",
        "marszalka",
        "marszałka",
        "admiral",
        "admirał",
        "admirala",
        "admirała",
        "komandor",
        "komandora",
        "rotmistrz",
        "rotmistrza",
        "hetman",
        "hetmana",
        "prof",
        "profesor",
        "profesora",
        "dr",
        "dra",
        "doktor",
        "doktora",
        "hab",
        "inz",
        "inż",
        "inzynier",
        "inżynier",
        "inzyniera",
        "inżyniera",
        "mgr",
        "doc",
        "docent",
        "docenta",
        "med",
        "n",
        "ks",
        "ksiadz",
        "ksiądz",
        "ksiedza",
        "księdza",
        "bp",
        "bpa",
        "biskup",
        "biskupa",
        "abp",
        "abpa",
        "arcybiskup",
        "arcybiskupa",
        "kard",
        "kardynal",
        "kardynał",
        "kardynala",
        "kardynała",
        "kan",
        "kanonik",
        "kanonika",
        "pral",
        "prał",
        "pralat",
        "prałat",
        "pralata",
        "prałata",
        "inf",
        "infulat",
        "infułat",
        "infulata",
        "infułata",
        "prym",
        "prymas",
        "prymasa",
        "o",
        "ojciec",
        "ojca",
        "sw",
        "św",
        "swiety",
        "święty",
        "swietego",
        "świętego",
        "swieta",
        "święta",
        "swietej",
        "świętej",
        "swietych",
        "świętych",
        "bl",
        "bł",
        "blog",
        "błog",
        "blogoslawiony",
        "błogosławiony",
        "blogoslawionego",
        "błogosławionego",
        "blogoslawiona",
        "błogosławiona",
        "blogoslawionej",
        "błogosławionej",
        "hr",
        "hrabia",
        "hrabiego",
        "hrabina",
        "hrabiny",
        "ksiaze",
        "książę",
        "ksiecia",
        "księcia",
        "ksiezna",
        "księżna",
        "ksieznej",
        "księżnej",
        "krol",
        "król",
        "krola",
        "króla",
        "krolowa",
        "królowa",
        "krolowej",
        "królowej",
        "prez",
        "prezydent",
        "prezydenta",
        "im",
        "imienia",
        "brat",
        "brata",
        "siostra",
        "siostry",
    }
)

_HOUSE_NUMBER_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<num>(?:\d+[A-Za-z]?(?:[/-]\d+[A-Za-z]?)?|b/?n|BN))"
    r"(?P<rest>(?:\s*,)?(?:\s+(?:lok\.?|m\.?|mieszk\.?).*)?)$",
    re.IGNORECASE,
)


def _normalize_street(street: str) -> str:
    return re.sub(r"\s+", " ", (street or "").strip())


def _fold_street_token(token: str) -> str:
    return token.lower().rstrip(".")


def _split_street_and_number(street: str) -> tuple[str, str]:
    match = _HOUSE_NUMBER_RE.match(street)
    if not match:
        return street, ""
    rest = match.group("rest") or ""
    return match.group("name").strip(), (match.group("num") + rest).strip()


def _join_street_and_number(name: str, number: str) -> str:
    name = re.sub(r"\s+", " ", name).strip(" ,\"„”")
    number = number.strip()
    if name and number:
        return f"{name} {number}"
    return name or number


def _strip_leading_tokens(tokens: List[str], allowed: frozenset[str]) -> List[str]:
    remaining = list(tokens)
    while remaining and _fold_street_token(remaining[0]) in allowed:
        remaining.pop(0)
    return remaining


def _prefer_numbered_slash_side(street: str) -> str:
    """Przy dwoch nazwach rozdzielonych '/' zostaw czlon z numerem budynku."""
    if "/" not in street:
        return street
    left, right = (part.strip() for part in street.split("/", 1))
    left_has_num = bool(re.search(r"\d", left))
    right_has_num = bool(re.search(r"\d", right))
    if left_has_num and not right_has_num:
        return left
    if right_has_num and not left_has_num:
        return right
    return street


def truncate_pickup_street(street: str, *, max_length: int = MAX_PICKUP_STREET_LENGTH) -> str:
    """Skroc ulice punktu odbioru do limitu Allegro, zachowujac numer budynku.

    Allegro One przyjmuje najwyzej 35 znakow i wymaga numeru w polu street.
    Zamiast ucinac koncowke, zdejmujemy przedrostki z przodu: typ ulicy
    (ul., al.), tytuly (gen., prof. dr hab., ks., sw.) i dopiero potem
    kolejne czlony nazwy. Krotkie adresy zostaja bez zmian.
    """
    normalized = _normalize_street(street)
    if len(normalized) <= max_length:
        return normalized

    working = _prefer_numbered_slash_side(normalized)
    if len(working) <= max_length:
        return working

    name, number = _split_street_and_number(working)
    tokens = name.split() if name else working.split()
    tokens = _strip_leading_tokens(tokens, _STREET_TYPE_PREFIXES)
    tokens = _strip_leading_tokens(tokens, _STREET_TITLE_TOKENS)

    candidate = _join_street_and_number(" ".join(tokens), number)
    if len(candidate) <= max_length:
        return candidate

    while len(tokens) > 1 and len(_join_street_and_number(" ".join(tokens), number)) > max_length:
        tokens.pop(0)

    candidate = _join_street_and_number(" ".join(tokens), number)
    if len(candidate) <= max_length:
        return candidate

    if number:
        budget = max_length - len(number) - 1
        if budget > 0 and tokens:
            return _join_street_and_number(tokens[-1][-budget:], number)
        return number[:max_length]
    return candidate[-max_length:].lstrip()


def shorten_product_name(full_name: str) -> str:
    words = full_name.strip().split()
    if len(words) >= 3:
        return f"{words[0]} {' '.join(words[-2:])}"
    return full_name


def resolve_carrier_id(delivery_method: str) -> Optional[str]:
    """Mapuj nazwe metody dostawy na carrier_id Allegro."""
    if not delivery_method:
        return None

    method_lower = delivery_method.lower()
    carrier_map = {
        "inpost": "INPOST",
        "paczkomat": "INPOST",
        "dhl": "DHL",
        "dpd": "DPD",
        "poczta": "POCZTA_POLSKA",
        "pocztex": "POCZTA_POLSKA",
        "ups": "UPS",
        "gls": "GLS",
        "fedex": "FEDEX",
        "orlen": "ALLEGRO",
        "allegro one": "ALLEGRO",
        "allegro kurier": "ALLEGRO",
        "allegro automat": "ALLEGRO",
    }

    for key, carrier_id in carrier_map.items():
        if key in method_lower:
            return carrier_id

    return "OTHER"


def build_sender(settings_store: Any) -> Dict[str, str]:
    """Zbuduj dane nadawcy z ustawien aplikacji."""
    sender = {
        "name": settings_store.get("SENDER_NAME") or "Alexandra Kaługa",
        "street": settings_store.get("SENDER_STREET") or "",
        "postalCode": settings_store.get("SENDER_ZIPCODE") or "",
        "city": settings_store.get("SENDER_CITY") or "",
        "countryCode": "PL",
        "phone": ensure_polish_phone_prefix(settings_store.get("SENDER_PHONE") or ""),
        "email": settings_store.get("SENDER_EMAIL") or "",
    }
    sender_company = settings_store.get("SENDER_COMPANY") or "Retriever Shop"
    if sender_company:
        sender["company"] = sender_company[:30]
    return sender


def receiver_phone_digits(phone: Any) -> str:
    """Wyciagnij same cyfry z numeru telefonu odbiorcy."""
    return re.sub(r"\D", "", str(phone or ""))


def ensure_polish_phone_prefix(phone: Any, *, country_code: str | None = "PL") -> str:
    """Dopisz +48, gdy numer z Allegro nie ma prefiksu miedzynarodowego.

    Shipment Management odrzuca numer bez prefiksu. Checkout-form i ustawienia
    nadawcy czasem maja same 9 cyfr. Numer zaczynajacy sie od + zostaje.
    """
    raw = str(phone or "").strip()
    if not raw:
        return ""
    if raw.startswith("+"):
        return raw

    digits = receiver_phone_digits(raw)
    if digits.startswith("00") and len(digits) > 4:
        return f"+{digits[2:]}"

    if (country_code or "PL").upper() != "PL":
        return raw
    if len(digits) == 9:
        return f"+48{digits}"
    if len(digits) == 11 and digits.startswith("48"):
        return f"+{digits}"
    return raw


def is_receiver_ready(order_data: Dict[str, Any]) -> bool:
    """Czy dane odbiorcy wystarcza do create-commands Allegro SM."""
    has_name = bool(
        (order_data.get("delivery_fullname") or "").strip()
        or (order_data.get("delivery_company") or "").strip()
    )
    if not has_name:
        return False
    if len(receiver_phone_digits(order_data.get("phone"))) < 9:
        return False

    point_id = (order_data.get("delivery_point_id") or "").strip()
    if point_id:
        return True

    street = (order_data.get("delivery_address") or "").strip()
    city = (order_data.get("delivery_city") or "").strip()
    postcode = (order_data.get("delivery_postcode") or "").strip()
    return bool(street and city and postcode)


def hydrate_receiver_from_checkout(
    order_data: Dict[str, Any],
    checkout_form: Dict[str, Any],
) -> Dict[str, Any]:
    """Uzupelnij lokalne dane odbiorcy swiezymi polami z checkout-form Allegro."""
    delivery = checkout_form.get("delivery") or {}
    address = delivery.get("address") or {}
    pickup = delivery.get("pickupPoint") or {}
    pickup_address = pickup.get("address") or {}

    first_name = (address.get("firstName") or "").strip()
    last_name = (address.get("lastName") or "").strip()
    name = f"{first_name} {last_name}".strip()
    company = (address.get("companyName") or "").strip()
    phone = (address.get("phoneNumber") or "").strip()

    if name:
        order_data["delivery_fullname"] = name
    if company:
        order_data["delivery_company"] = company
    if phone:
        order_data["phone"] = phone

    street = (address.get("street") or "").strip()
    city = (address.get("city") or "").strip()
    postcode = (address.get("zipCode") or "").strip()
    country = (address.get("countryCode") or "").strip()
    if street:
        order_data["delivery_address"] = street
    if city:
        order_data["delivery_city"] = city
    if postcode:
        order_data["delivery_postcode"] = postcode
    if country:
        order_data["delivery_country_code"] = country

    point_id = (pickup.get("id") or "").strip()
    if point_id:
        order_data["delivery_point_id"] = point_id
    point_name = (pickup.get("name") or "").strip()
    if point_name:
        order_data["delivery_point_name"] = point_name
    if (pickup_address.get("street") or "").strip():
        order_data["delivery_point_address"] = pickup_address["street"].strip()
    if (pickup_address.get("zipCode") or "").strip():
        order_data["delivery_point_postcode"] = pickup_address["zipCode"].strip()
    if (pickup_address.get("city") or "").strip():
        order_data["delivery_point_city"] = pickup_address["city"].strip()

    return order_data


def build_receiver(order_data: Dict[str, Any]) -> Dict[str, str]:
    """Zbuduj dane odbiorcy z danych zamowienia."""
    point_id = order_data.get("delivery_point_id", "")
    street = order_data.get("delivery_address", "")
    postal_code = order_data.get("delivery_postcode", "")
    city = order_data.get("delivery_city", "")

    if point_id:
        street = order_data.get("delivery_point_address") or street
        postal_code = order_data.get("delivery_point_postcode") or postal_code
        city = order_data.get("delivery_point_city") or city
        street = truncate_pickup_street(street)

    receiver = {
        "name": order_data.get("delivery_fullname", ""),
        "street": street,
        "postalCode": postal_code,
        "city": city,
        "countryCode": order_data.get("delivery_country_code", "PL"),
        "email": order_data.get("email", ""),
        "phone": ensure_polish_phone_prefix(
            order_data.get("phone", ""),
            country_code=order_data.get("delivery_country_code") or "PL",
        ),
    }

    company = (order_data.get("delivery_company") or "").strip()
    if company:
        receiver["company"] = company[:30]

    if point_id:
        receiver["point"] = point_id

    return receiver


def choose_package_dimensions(products: List[Dict[str, Any]]) -> Dict[str, int]:
    """Dobierz wymiary paczki (InPost A/B: width max 38, height 8/19)."""
    total_qty = sum(product.get("quantity", 1) for product in products)
    if total_qty > 5:
        return {"length": 40, "width": 38, "height": 19}
    return {"length": 40, "width": 38, "height": 8}


def build_label_references(products: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    """Zbuduj textOnLabel i referenceNumber zgodne z limitami Allegro."""
    product_names = []
    for product in products:
        name = shorten_product_name(product.get("name", ""))
        quantity = product.get("quantity", 1)
        attributes = product.get("attributes", "")
        label = name
        if attributes:
            label = f"{name} ({attributes})"
        if quantity > 1:
            label = f"{label} x{quantity}"
        if label:
            product_names.append(label)

    if not product_names:
        return None, None

    raw_ref = "; ".join(product_names)
    normalized = unicodedata.normalize("NFKD", raw_ref)
    ascii_ref = "".join(char for char in normalized if not unicodedata.combining(char))
    sanitized = re.sub(r"[^a-zA-Z0-9 _/\-]", "", ascii_ref)
    label_text = sanitized[:30]
    return label_text, label_text


def build_packages(products: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Zbuduj payload paczek i referenceNumber dla Shipment Management."""
    dimensions = choose_package_dimensions(products)
    text_on_label, reference_number = build_label_references(products)

    package = {
        "type": "PACKAGE",
        "weight": {"value": 1.0, "unit": "KILOGRAMS"},
        "length": {"value": dimensions["length"], "unit": "CENTIMETER"},
        "width": {"value": dimensions["width"], "unit": "CENTIMETER"},
        "height": {"value": dimensions["height"], "unit": "CENTIMETER"},
    }
    if text_on_label:
        package["textOnLabel"] = text_on_label

    return [package], reference_number


def build_additional_services(carrier_id: Optional[str]) -> Optional[List[str]]:
    """Zwroc dodatkowe uslugi dla przewoznika."""
    if carrier_id == "INPOST":
        return ["sendingAtPoint"]
    return None


def build_cod_payload(order_data: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """Zbuduj payload pobrania dla zamowien COD."""
    if not is_cod_order(
        order_data.get("payment_method_cod", "0"),
        order_data.get("payment_method", ""),
    ):
        return None

    cod_amount = calculate_cod_amount(order_data)
    if cod_amount <= 0:
        return None

    return {"amount": str(cod_amount), "currency": "PLN"}


__all__ = [
    "build_additional_services",
    "build_cod_payload",
    "build_label_references",
    "build_packages",
    "build_receiver",
    "build_sender",
    "choose_package_dimensions",
    "ensure_polish_phone_prefix",
    "hydrate_receiver_from_checkout",
    "is_receiver_ready",
    "receiver_phone_digits",
    "truncate_pickup_street",
    "MAX_PICKUP_STREET_LENGTH",
    "resolve_carrier_id",
    "shorten_product_name",
]