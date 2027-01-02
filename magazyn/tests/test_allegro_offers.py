from decimal import Decimal
import re




from magazyn.db import get_session
from magazyn.models.allegro import AllegroOffer
from magazyn.models.products import Product, ProductSize
import magazyn.allegro as allegro_views


def test_offers_and_prices_page_shows_searchable_mapping_dropdown(client, login):
    with get_session() as session:
        product = Product(name="Szelki treningowe", color="Zielone")
        session.add(product)
        session.flush()
        size = ProductSize(
            product_id=product.id,
            size="L",
            quantity=8,
            barcode="5901234567890",
        )
        session.add(size)
        session.flush()
        session.add(
            AllegroOffer(
                offer_id="offer-prices-1",
                title="Szelki treningowe Allegro",
                price=Decimal("149.99"),
                product_id=product.id,
                product_size_id=size.id,
                ean="5901234567890",
            )
        )

    response = client.get("/offers-and-prices")

    assert response.status_code == 200
    body = response.data.decode("utf-8")
    assert "Szukaj produktu lub EAN..." in body
    assert 'class="modal"' in body
    assert "showModal()" in body
    assert 'x-model="searchQuery"' in body
    assert "Powiaz oferte z magazynem" in body
    assert "Brak pozycji pasujacych do wyszukiwania." in body
    assert "bg-base-100" in body
    assert "Szelki treningowe" in body
    assert "EAN: 5901234567890" in body


def test_offers_and_prices_page_links_offer_after_fetching_ean(client, login, monkeypatch):
    with get_session() as session:
        product = Product(name="Amortyzator do smyczy dla średniego psa", color="Żółty")
        session.add(product)
        session.flush()
        size = ProductSize(
            product_id=product.id,
            size="Uniwersalny",
            quantity=4,
            barcode="6971273115538",
        )
        session.add(size)
        session.flush()
        session.add(
            AllegroOffer(
                offer_id="offer-yellow-1",
                title="Amortyzator do smyczy dla średniego psa Truelove żółty",
                price=Decimal("89.99"),
                product_id=None,
                product_size_id=None,
                ean=None,
            )
        )

    monkeypatch.setattr(allegro_views, "_get_ean_for_offer", lambda offer_id: "6971273115538")

    response = client.get("/offers-and-prices")

    assert response.status_code == 200
    with get_session() as session:
        offer = session.query(AllegroOffer).filter_by(offer_id="offer-yellow-1").first()
        assert offer is not None
        assert offer.ean == "6971273115538"
        assert offer.product_id == product.id
        assert offer.product_size_id == size.id


def test_link_offer_to_product_size_updates_relation(client, login):
    with get_session() as session:
        product_current = Product(name="Smycz stara")
        product_target = Product(name="Smycz nowa", color="Granatowa")
        session.add_all([product_current, product_target])
        session.flush()

        size_target = ProductSize(
            product_id=product_target.id,
            size="L",
            quantity=3,
            barcode="ABC123",
        )
        session.add(size_target)
        session.flush()

        offer_id = "offer-2"
        session.add(
            AllegroOffer(
                offer_id=offer_id,
                title="Oferta Smyczy",
                price=Decimal("59.99"),
                product_id=product_current.id,
            )
        )

    response = client.post(
        f"/allegro/link/{offer_id}",
        data={"product_size_id": size_target.id},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert response.request.path == "/offers-and-prices"
    body = response.data.decode("utf-8")
    assert "Oferta Smyczy" in body
    offer_row = body[body.index("Oferta Smyczy"):][:400]
    assert "Potwierdzona" in offer_row

    with get_session() as session:
        updated = (
            session.query(AllegroOffer)
            .filter(AllegroOffer.offer_id == offer_id)
            .one()
        )
        assert updated.product_size_id == size_target.id
        assert updated.product_id == product_target.id


def test_link_offer_without_size_id_clears_relation(client, login):
    """Dopasowanie ofert jest teraz wylacznie po rozmiarze/SKU - wyslanie
    formularza bez product_size_id usuwa powiazanie (nie linkuje juz samego
    produktu)."""
    with get_session() as session:
        product = Product(name="Obroża miejska", color="Czarna")
        session.add(product)
        session.flush()
        size = ProductSize(product_id=product.id, size="Uniwersalny", quantity=2, barcode="XYZ999")
        session.add(size)
        session.flush()

        offer_id = "offer-3"
        session.add(
            AllegroOffer(
                offer_id=offer_id,
                title="Obroża bez rozmiaru",
                price=Decimal("39.99"),
                product_id=product.id,
                product_size_id=size.id,
            )
        )

    response = client.post(
        f"/allegro/link/{offer_id}",
        data={},
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert response.request.path == "/offers-and-prices"
    body = response.data.decode("utf-8")
    assert "Obroża bez rozmiaru" in body
    offer_row = body[body.index("Obroża bez rozmiaru"):][:600]
    assert "Niepowiązana" in offer_row

    with get_session() as session:
        updated = (
            session.query(AllegroOffer)
            .filter(AllegroOffer.offer_id == offer_id)
            .one()
        )
        assert updated.product_id is None
        assert updated.product_size_id is None


def test_offers_without_inventory_are_listed_first(client, login):
    with get_session() as session:
        product_a = Product(name="Produkt A")
        product_b = Product(name="Produkt B")
        session.add_all([product_a, product_b])
        session.flush()

        size_a = ProductSize(product_id=product_a.id, size="S")
        size_b = ProductSize(product_id=product_b.id, size="M")
        session.add_all([size_a, size_b])
        session.flush()

        session.add_all(
            [
                AllegroOffer(
                    offer_id="offer-unlinked",
                    title="ZZZ Oferta bez przypisania",
                    price=Decimal("10.00"),
                ),
                AllegroOffer(
                    offer_id="offer-alpha",
                    title="AAA Oferta powiązana",
                    price=Decimal("20.00"),
                    product_size_id=size_a.id,
                    product_id=product_a.id,
                ),
                AllegroOffer(
                    offer_id="offer-omega",
                    title="OOO Oferta powiązana",
                    price=Decimal("30.00"),
                    product_size_id=size_b.id,
                    product_id=product_b.id,
                ),
            ]
        )

    response = client.get("/offers-and-prices?per_page=100")
    body = response.data.decode("utf-8")

    tbody_match = re.search(r"<tbody>(.*?)</tbody>", body, re.S)
    assert tbody_match

    titles = re.findall(r'<div class="font-semibold">(.*?)</div>', tbody_match.group(1))

    # Nieprzypisane oferty maja byc na poczatku, reszta posortowana po tytule.
    assert titles == [
        "ZZZ Oferta bez przypisania",
        "AAA Oferta powiązana",
        "OOO Oferta powiązana",
    ]
