"""
Serwis email do klienta - transakcyjne wiadomosci.

Dla zamowien Allegro (@allegromail.pl) wiadomosci ida przez Messaging API
z potwierdzeniem statusu DELIVERED/VERIFYING. Dla pozostalych adresow
uzywamy SMTP z szablonami HTML.

Szablony plain-text (templates/messages/) odzwierciedlaja tresc maili HTML.
"""

import logging
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

from flask import render_template

from ..domain.order_platform import is_woo_order
from ..config import settings
from .allegro_order_notifications import send_order_message
from .notification_delivery import DeliveryResult, is_allegro_proxy_email
from .tracking import get_tracking_url

logger = logging.getLogger(__name__)


def _get_order_page_url(token: str) -> str:
    """Zbuduj URL strony zamowienia klienta."""
    base = getattr(settings, "APP_BASE_URL", "") or ""
    base = base.rstrip("/")
    if not base:
        return ""
    return f"{base}/zamowienie/{token}"


def _html_to_plain_text(html: str) -> str:
    """Konwertuj HTML na czytelny plain text.

    Allegro wyswietla plain text czesc emaila w Centrum Wiadomosci,
    wiec ta konwersja musi byc czytelna.
    """
    text = html
    # Usun komentarze HTML (w tym warunkowe <!--[if mso]-->)
    text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
    # Usun bloki <style> i <script>
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<script[^>]*>.*?</script>', '', text, flags=re.DOTALL | re.IGNORECASE)
    # Usun <head> caly blok
    text = re.sub(r'<head[^>]*>.*?</head>', '', text, flags=re.DOTALL | re.IGNORECASE)
    # Usun <img> - zostaw tylko alt text
    text = re.sub(r'<img\s[^>]*alt=["\']([^"\']*)["\'][^>]*>', r'\1', text, flags=re.IGNORECASE)
    text = re.sub(r'<img[^>]*>', '', text, flags=re.IGNORECASE)
    # Zamien <br> i <hr> na nowe linie
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<hr\s*/?>', '\n---\n', text, flags=re.IGNORECASE)
    # Zamien naglowki na tekst z nowa linia
    text = re.sub(r'<h[1-3][^>]*>(.*?)</h[1-3]>', r'\n\1\n', text, flags=re.IGNORECASE | re.DOTALL)
    # Zamien <p> na nowe linie
    text = re.sub(r'<p[^>]*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>', '', text, flags=re.IGNORECASE)
    # Zamien <li> na myslnik
    text = re.sub(r'<li[^>]*>', '\n- ', text, flags=re.IGNORECASE)
    # Zamien <td> na separator (tabelka -> kolumny oddzielone spacja)
    text = re.sub(r'</td>\s*<td[^>]*>', '  ', text, flags=re.IGNORECASE)
    text = re.sub(r'</tr>', '\n', text, flags=re.IGNORECASE)
    # Wyciagnij linki: <a href="URL">text</a> -> text (URL)
    text = re.sub(
        r'<a\s[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        r'\2 (\1)',
        text, flags=re.IGNORECASE | re.DOTALL,
    )
    # Wyciagnij <strong>/<b>
    text = re.sub(r'<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>', r'\1', text, flags=re.IGNORECASE | re.DOTALL)
    # Usun wszystkie pozostale tagi HTML
    text = re.sub(r'<[^>]+>', '', text)
    # Usun HTML entities
    text = text.replace('&nbsp;', ' ').replace('&amp;', '&')
    text = text.replace('&lt;', '<').replace('&gt;', '>')
    # Wyczysc spacje na poczatku/koncu linii i wielokrotne spacje
    lines = [line.strip() for line in text.split('\n')]
    # Usun puste linie na poczatku
    while lines and not lines[0]:
        lines.pop(0)
    # Scal wielokrotne puste linie w jedna
    result = []
    prev_empty = False
    for line in lines:
        if not line:
            if not prev_empty:
                result.append('')
            prev_empty = True
        else:
            result.append(line)
            prev_empty = False
    return '\n'.join(result).strip()


def _send_html_email(
    to_email: str,
    subject: str,
    html_body: str,
    attachment: bytes | None = None,
    attachment_filename: str | None = None,
    reply_to: str | None = None,
) -> bool:
    """Wyslij email HTML przez SMTP.

    Plain text jest automatycznie generowany z HTML, poniewaz
    Allegro wyswietla emaile @allegromail.pl jako wiadomosci
    w Centrum Wiadomosci, uzywajac wersji plain text.
    """
    smtp_server = getattr(settings, "SMTP_SERVER", "") or ""
    if not smtp_server or not to_email:
        logger.warning(
            "Brak konfiguracji SMTP lub adresu odbiorcy - email nie wyslany"
        )
        return False

    smtp_port = int(getattr(settings, "SMTP_PORT", 0) or 587)
    smtp_user = getattr(settings, "SMTP_USERNAME", "") or ""
    smtp_pass = getattr(settings, "SMTP_PASSWORD", "") or ""
    from_name = getattr(settings, "EMAIL_FROM_NAME", "") or "Retriever Shop"
    from_addr = smtp_user or "noreply@retrievershop.pl"

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((from_name, from_addr))
    msg["To"] = to_email
    msg["Reply-To"] = (reply_to or "").strip() or from_addr

    # Wersja plain text - generowana z HTML (Allegro wyswietla te wersje)
    plain_text = _html_to_plain_text(html_body)
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")

    if attachment and attachment_filename:
        maintype = "application"
        subtype = "pdf"
        if attachment_filename.endswith(".pdf"):
            maintype, subtype = "application", "pdf"
        msg.add_attachment(
            attachment,
            maintype=maintype,
            subtype=subtype,
            filename=attachment_filename,
        )

    try:
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_server, smtp_port) as smtp:
                if smtp_user:
                    smtp.login(smtp_user, smtp_pass)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(smtp_server, smtp_port) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                if smtp_user:
                    smtp.login(smtp_user, smtp_pass)
                smtp.send_message(msg)
        logger.info("Email wyslany do %s: %s", to_email, subject)
        return True
    except Exception as exc:
        logger.error("Blad wysylki email do %s: %s", to_email, exc)
        return False


def _render_message_text(template_name: str, **ctx) -> str:
    """Renderuj szablon plain-text dla Centrum Wiadomości Allegro."""
    return render_template(f"messages/{template_name}", **ctx).strip()


def deliver_customer_notification(
    order,
    *,
    subject: str,
    html_body: str,
    text_body: str | None = None,
    attachment: bytes | None = None,
    attachment_filename: str | None = None,
) -> DeliveryResult:
    """
    Dostarcz powiadomienie: Allegro Messaging API dla @allegromail.pl,
    w przeciwnym razie SMTP.
    """
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    if is_allegro_proxy_email(email):
        body = text_body or _html_to_plain_text(html_body)
        return send_order_message(
            order,
            body,
            attachment=attachment,
            attachment_filename=attachment_filename,
        )

    ok = _send_html_email(
        to_email=email,
        subject=subject,
        html_body=html_body,
        attachment=attachment,
        attachment_filename=attachment_filename,
    )
    if ok:
        return DeliveryResult(success=True, channel="smtp")
    return DeliveryResult(success=False, channel="smtp", error="SMTP send failed")


def _load_order_context(order):
    """Przygotuj wspolny kontekst danych zamowienia do szablonow email."""
    products = []
    for op in order.products:
        price = float(op.price_brutto) if op.price_brutto else 0
        products.append({
            "name": op.name or "Produkt",
            "quantity": op.quantity or 1,
            "price": price,
            "attributes": op.attributes,
        })
    products_total = sum(p["price"] * p["quantity"] for p in products)
    delivery_cost = float(order.delivery_price) if order.delivery_price else 0
    order_total = products_total + delivery_cost

    order_page_url = ""
    if order.customer_token:
        order_page_url = _get_order_page_url(order.customer_token)

    # Skrocony ID zamowienia do wyswietlenia
    oid = order.order_id or ""
    display_id = oid[:20] + "..." if len(oid) > 20 else oid

    return {
        "order_id": display_id,
        "products": products,
        "products_total": products_total,
        "delivery_cost": delivery_cost,
        "order_total": order_total,
        "order_page_url": order_page_url,
        "delivery_method": order.delivery_method or "",
    }


def send_order_confirmation(order) -> DeliveryResult:
    """Wyslij email z potwierdzeniem zamowienia."""
    email = order.email
    if not email:
        logger.debug(
            "Brak adresu email dla zamowienia %s - pomijam", order.order_id
        )
        return DeliveryResult(success=False, channel="none", error="Brak email")

    ctx = _load_order_context(order)
    html = render_template("emails/order_confirmation.html", **ctx)
    text = _render_message_text("order_confirmation.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=f"Potwierdzenie zamowienia #{ctx['order_id']} - Retriever Shop",
        html_body=html,
        text_body=text,
    )


def send_shipment_notification(order) -> DeliveryResult:
    """Wyslij email o nadaniu przesylki."""
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    tracking_number = order.delivery_package_nr
    if not tracking_number:
        logger.debug(
            "Brak numeru przesylki dla %s - pomijam email", order.order_id
        )
        return DeliveryResult(success=False, channel="none", error="Brak trackingu")

    tracking_url = None
    try:
        tracking_url = get_tracking_url(
            order.courier_code,
            order.delivery_package_module,
            tracking_number,
            order.delivery_method,
        )
    except Exception as exc:
        logger.debug(
            "Nie udało się zbudować linku śledzenia dla zamówienia %s: %s",
            order.order_id,
            exc,
        )

    ctx = _load_order_context(order)
    ctx["tracking_number"] = tracking_number
    ctx["tracking_url"] = tracking_url
    ctx["carrier"] = order.delivery_method or ""

    template = "shipment_notification"
    subject = f"Przesylka nadana - zamowienie #{ctx['order_id']} - Retriever Shop"
    if is_woo_order(order):
        template = "shop_order_sent"
        number = order.external_order_id or ctx["order_id"]
        ctx["order_id"] = number
        subject = f"Zam\u00f3wienie #{number} jest spakowane do wysy\u0142ki - Retriever Shop"
        # Bez potwierdzonej przesylki ShipX zwraca swoje ID zamiast numeru
        # nadania (24 cyfry). Takiego numeru nie da sie sledzic.
        if "inpost" in (order.courier_code or "").lower() and len(str(tracking_number)) != 24:
            ctx["tracking_number"] = ctx["tracking_url"] = None

    html = render_template(f"emails/{template}.html", **ctx)
    text = _render_message_text("shipment_notification.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=subject,
        html_body=html,
        text_body=text,
    )


def send_invoice_email(
    order, pdf_data: bytes | None = None, pdf_filename: str | None = None
) -> DeliveryResult:
    """Wyslij email z faktura (opcjonalnie z PDF w zalaczniku)."""
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    ctx = _load_order_context(order)

    # Data zamowienia do szablonu
    from datetime import datetime
    date_add = getattr(order, "date_add", None)
    if date_add:
        if isinstance(date_add, (int, float)):
            ctx["order_date"] = datetime.fromtimestamp(date_add).strftime("%Y-%m-%d")
        else:
            ctx["order_date"] = str(date_add)[:10]
    else:
        ctx["order_date"] = ""

    invoice_data = None
    if order.want_invoice:
        invoice_data = {
            "company": order.invoice_company,
            "nip": order.invoice_nip,
            "name": order.invoice_fullname,
            "address": order.invoice_address,
            "city": order.invoice_city,
            "postcode": order.invoice_postcode,
        }
    ctx["invoice_data"] = invoice_data

    html = render_template("emails/invoice_email.html", **ctx)
    text = _render_message_text("invoice_email.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=f"Faktura do zamowienia #{ctx['order_id']} - Retriever Shop",
        html_body=html,
        text_body=text,
        attachment=pdf_data,
        attachment_filename=pdf_filename,
    )


def send_delivery_confirmation(order) -> DeliveryResult:
    """Wyslij email o dostarczeniu przesylki."""
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    ctx = _load_order_context(order)
    html = render_template("emails/delivery_confirmation.html", **ctx)
    text = _render_message_text("delivery_confirmation.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=f"Zamowienie #{ctx['order_id']} dostarczone - Retriever Shop",
        html_body=html,
        text_body=text,
    )


def send_invoice_correction(
    order,
    reason: str = "",
    refund_amount: float | None = None,
    pdf_data: bytes | None = None,
    pdf_filename: str | None = None,
    invoice_number: str = "",
    *,
    is_unclaimed: bool = False,
) -> DeliveryResult:
    """Wyslij email z korekta faktury (odpowiednik automatyzacji BL 90895)."""
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    ctx = _load_order_context(order)
    ctx["reason"] = reason
    ctx["refund_amount"] = refund_amount
    ctx["invoice_number"] = invoice_number
    ctx["is_unclaimed"] = is_unclaimed

    html = render_template("emails/invoice_correction.html", **ctx)
    text = _render_message_text("invoice_correction.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=f"Korekta za zamowienie nr {ctx['order_id']}",
        html_body=html,
        text_body=text,
        attachment=pdf_data,
        attachment_filename=pdf_filename,
    )


def send_contact_form_message(
    *,
    to_email: str,
    reply_to_email: str,
    reply_to_name: str = "",
    subject: str,
    topic: str = "",
    phone: str = "",
    message: str,
    source_ip: str = "",
    page_url: str = "",
) -> bool:
    """Wyslij wiadomosc z formularza Kontakt (SMTP, Reply-To = klient)."""
    dest = (to_email or "").strip()
    reply = (reply_to_email or "").strip()
    body = (message or "").strip()
    if not dest or not reply or not body:
        logger.warning("contact_form: brak to/reply_to/message")
        return False

    name = (reply_to_name or "").strip() or reply
    topic_label = (topic or "").strip() or "Inne"
    phone_label = (phone or "").strip() or "—"

    def _esc(value: str) -> str:
        return (
            (value or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    safe_msg = _esc(body).replace("\n", "<br>\n")
    html = f"""<!DOCTYPE html>
<html><body style="font-family:Arial,sans-serif;color:#17383E;line-height:1.5">
  <h2 style="margin:0 0 12px">Nowa wiadomość z formularza Kontakt</h2>
  <p style="margin:0 0 8px"><strong>Imię:</strong> {_esc(name)}</p>
  <p style="margin:0 0 8px"><strong>E-mail:</strong> {_esc(reply)}</p>
  <p style="margin:0 0 8px"><strong>Telefon:</strong> {_esc(phone_label)}</p>
  <p style="margin:0 0 8px"><strong>Temat:</strong> {_esc(topic_label)}</p>
  <hr style="border:none;border-top:1px solid #ddd;margin:16px 0">
  <p style="margin:0 0 8px"><strong>Wiadomość:</strong></p>
  <p style="margin:0 0 16px">{safe_msg}</p>
  <hr style="border:none;border-top:1px solid #ddd;margin:16px 0">
  <p style="margin:0;font-size:12px;color:#5A6B6B">
    IP: {_esc(source_ip) or "—"} · Strona: {_esc(page_url) or "https://retrievershop.pl/kontakt/"}
  </p>
</body></html>"""
    subj = (subject or "").strip() or f"[Retriever Shop] {topic_label} — {name}"
    reply_hdr = formataddr((name, reply)) if name else reply
    ok = _send_html_email(
        to_email=dest,
        subject=subj,
        html_body=html,
        reply_to=reply_hdr,
    )
    if ok:
        logger.info("Contact form mail wyslany do %s od %s", dest, reply)
    return ok


def send_newsletter_welcome(
    *,
    to_email: str,
    first_name: str = "",
    coupon_code: str,
    discount_percent: int = 10,
    valid_days: int = 30,
    shop_url: str = "https://retrievershop.pl/produkty/",
) -> bool:
    """Wyslij welcome newsletter z kodem rabatowym (SMTP, poza WP/MailPoet)."""
    email = (to_email or "").strip()
    if not email or not coupon_code:
        logger.warning("newsletter_welcome: brak email lub kodu kuponu")
        return False

    ctx = {
        "email": email,
        "first_name": (first_name or "").strip(),
        "coupon_code": coupon_code,
        "discount_percent": int(discount_percent),
        "valid_days": int(valid_days),
        "shop_url": shop_url or "https://retrievershop.pl/produkty/",
        "hero_image_url": (
            "https://retrievershop.pl/wp-content/uploads/2024/08/"
            "Projekt-bez-nazwy-3.png"
        ),
        "order_page_url": "",
    }
    html = render_template("emails/newsletter_welcome.html", **ctx)
    text = _render_message_text("newsletter_welcome.txt", **ctx)
    subject = f"Twoj rabat {ctx['discount_percent']}% do Retriever Shop!"
    # Newsletter nie jest powiazany z Order — zawsze SMTP.
    ok = _send_html_email(to_email=email, subject=subject, html_body=html)
    if ok:
        logger.info("Newsletter welcome wyslany do %s (kupon %s)", email, coupon_code)
    else:
        # Zachowaj plain text w logu dla diagnostyki (bez wysylki ponownie)
        logger.debug("newsletter_welcome plain preview: %s", text[:200])
    return ok


def send_refund_notification(
    order,
    reason: str = "",
    refund_amount: float | None = None,
    items: list | None = None,
) -> DeliveryResult:
    """Wyslij email z potwierdzeniem zwrotu pieniedzy (bez korekty faktury)."""
    email = order.email
    if not email:
        return DeliveryResult(success=False, channel="none", error="Brak email")

    ctx = _load_order_context(order)
    ctx["reason"] = reason
    ctx["refund_amount"] = refund_amount
    ctx["items"] = items or []

    html = render_template("emails/refund_notification.html", **ctx)
    text = _render_message_text("refund_notification.txt", **ctx)
    return deliver_customer_notification(
        order,
        subject=f"Potwierdzenie zwrotu - zamowienie #{ctx['order_id']} - Retriever Shop",
        html_body=html,
        text_body=text,
    )
