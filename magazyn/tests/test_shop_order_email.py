"""Sklep: jeden mail o zamowieniu, po wydrukowaniu etykiety."""

from decimal import Decimal
from unittest.mock import patch

from magazyn.db import get_session
from magazyn.models.orders import Order, OrderProduct
from magazyn.services.order_status import add_order_status


def test_shop_order_gets_single_mail_after_label(app):
    with app.app_context():
        with get_session() as db:
            db.add(Order(order_id="woo_9300", external_order_id="9300", platform="woocommerce",
                         email="klient@example.com", courier_code="INPOST"))
            db.add(OrderProduct(order_id="woo_9300", name="Obroza", quantity=1, price_brutto=Decimal("64.00")))
            db.commit()

        with patch("magazyn.services.email_service._send_html_email", return_value=True) as send:
            with get_session() as db:
                add_order_status(db, "woo_9300", "pobrano")
                db.commit()
            assert send.call_count == 0

            number = "620999663659220676308546"
            for status in ("wydrukowano", "wyslano"):
                with get_session() as db:
                    add_order_status(db, "woo_9300", status, tracking_number=number)
                    db.commit()

        assert send.call_count == 1
        html = send.call_args.kwargs["html_body"]
        assert number in html and "Obroza" in html
        assert "inpost.pl/sledzenie" in html
