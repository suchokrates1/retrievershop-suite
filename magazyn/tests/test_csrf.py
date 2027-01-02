"""Ochrona CSRF: formularze maja token, a serwer bez niego odmawia."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from magazyn.db import get_session
from magazyn.models.allegro import AllegroOffer
from magazyn.models.products import Product, ProductSize

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
TOKEN = ("csrf_token", "hidden_tag", "hidden_fields()")


def test_kazdy_formularz_post_ma_token():
    missing = []
    for path in TEMPLATES.rglob("*.html"):
        source = path.read_text(encoding="utf-8")
        for form in re.finditer(r"<form\b([^>]*)>(.*?)</form>", source, re.S | re.I):
            tag, body = form.groups()
            # Adres z JavaScriptu to koszyk TIP-TOP, czyli cudza strona.
            if re.search(r"method=[\"']post", tag, re.I) and 'action="${' not in tag:
                if not any(token in body for token in TOKEN):
                    missing.append(f"{path.relative_to(TEMPLATES)}: <form{tag}>")
    assert missing == []


@pytest.fixture
def protected(client, app, login):
    app.config["WTF_CSRF_ENABLED"] = True
    return client


def test_powiazanie_oferty_z_wlaczona_ochrona(protected):
    with get_session() as db:
        product = Product(category="Szelki", color="Czarny")
        product.sizes = [ProductSize(size="M", quantity=1)]
        db.add_all([product, AllegroOffer(offer_id="777", title="Szelki", price=10)])
        db.flush()
        size_id = product.sizes[0].id
    url = "/allegro/link/777"
    page = protected.get(url).get_data(as_text=True)
    form = re.search(r'<form method="post">.*?</form>', page, re.S).group(0)
    token = re.search(r'name="csrf_token" value="([^"]+)"', form).group(1)

    assert protected.post(url, data={"product_size_id": size_id}).status_code == 400
    answer = protected.post(url, data={"product_size_id": size_id, "csrf_token": token})
    assert answer.status_code == 302
    with get_session() as db:
        assert db.query(AllegroOffer).one().product_size_id == size_id


def test_skan_bez_tokenu_jest_odrzucany(protected):
    assert protected.post("/barcode_scan", json={"barcode": "1"}).status_code == 400


def test_adresy_dla_sklepu_dzialaja_bez_tokenu(protected):
    # 401 to odmowa podpisu, a nie brak tokenu CSRF.
    assert protected.post("/api/shop-mail/newsletter-welcome", data=b"{}").status_code == 401
