"""Przegladarka: wybor produktu na podgladzie faktury."""

from __future__ import annotations

import pandas as pd

from magazyn.db import get_session
from magazyn.models.products import Product, ProductSize
from magazyn.tests.test_stocktake_ui import _login, live_server, pytestmark  # noqa: F401


def test_wybor_produktu_zamyka_liste_i_trafia_do_formularza(page, live_server, tmp_path):  # noqa: F811
    app, port = live_server["app"], live_server["port"]
    with app.app_context(), get_session() as db:
        product = Product(category="Smycz", brand="Truelove", series="L'eau", color="Czarny")
        product.sizes = [ProductSize(size="L", quantity=0)]
        db.add(product)
        db.flush()
        size_id = product.sizes[0].id
    path = tmp_path / "faktura.xlsx"
    pd.DataFrame([{"Nazwa": "Zupełnie inna rzecz", "Kolor": "", "Rozmiar": "M", "Ilość": 1,
                   "Cena": 5, "Barcode": "5901234123457"}]).to_excel(path, index=False)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _login(page, port, app)
    page.goto(f"http://127.0.0.1:{port}/import_invoice")
    page.set_input_files("input[type=file]", str(path))
    page.get_by_role("button", name="Zaimportuj").click()

    trigger = page.locator(".dropdown-trigger").first
    trigger.click()
    page.get_by_placeholder("Szukaj produktu...").fill("l'eau")
    option = page.locator(f'.dropdown-item[data-ps-id="{size_id}"]')
    option.click()
    assert "L'eau" in trigger.inner_text()
    assert page.locator('input[name="ps_id_0"]').input_value() == str(size_id)
    option.wait_for(state="hidden")
    page.get_by_role("button", name="Potwierdź import").click()
    page.wait_for_url("**/items*")
    with app.app_context(), get_session() as db:
        assert db.get(ProductSize, size_id).quantity == 1
    assert errors == []
