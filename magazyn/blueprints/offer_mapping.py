"""Potwierdzanie powiazan ofert Allegro i dodatkowe kody rozmiarow."""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..auth import login_required
from ..db import get_session
from ..domain import offer_mapping
from ..domain.product_codes import add_code
from ..models.allegro import AllegroOffer
from ..models.orders import OrderProduct
from ..models.products import ProductSize, ProductSizeCode
from ..services import offer_mapping_view as view

bp = Blueprint("offer_mapping", __name__)


def _back():
    return redirect(url_for("offer_mapping.index", status=request.form.get("status") or None))


def _chosen_size(db):
    size_id = view.parse_size_choice(request.form.get("product_size_id"))
    return db.get(ProductSize, size_id) if size_id else None


@bp.route("/allegro/mapping")
@login_required
def index():
    with get_session() as db:
        context = view.build_context(db, request.args.get("status", ""))
    return render_template("allegro/offer_mapping.html", **context)


@bp.route("/allegro/mapping/<offer_id>/confirm", methods=["POST"])
@login_required
def confirm(offer_id):
    with get_session() as db:
        offer = db.query(AllegroOffer).filter_by(offer_id=offer_id).first()
        if offer is None:
            abort(404)
        product_size = _chosen_size(db)
        if product_size is None:
            flash("Wybierz rozmiar z listy.", "error")
            return _back()
        updated, warning = view.confirm(
            db, offer, product_size, learn=bool(request.form.get("learn_code"))
        )
        message = f"Potwierdzono: {offer.title} -> {offer_mapping.size_label(product_size)}."
        if updated:
            message += f" Pozycje w niespakowanych zamówieniach: {updated}."
    flash(message, "success")
    if warning:
        flash(warning, "warning")
    return _back()


@bp.route("/allegro/mapping/items/<int:item_id>/assign", methods=["POST"])
@login_required
def assign_item(item_id):
    """Wskaz rozmiar pozycji zamowienia, z ktorej stan jeszcze nie zszedl."""
    with get_session() as db:
        item = db.get(OrderProduct, item_id)
        if item is None or item.match_source != offer_mapping.MATCH_UNRESOLVED:
            abort(404)
        product_size = _chosen_size(db)
        if product_size is None:
            flash("Wybierz rozmiar z listy.", "error")
            return _back()
        item.product_size_id = product_size.id
        item.match_source = offer_mapping.MATCH_MANUAL
    flash("Przypisano rozmiar do pozycji zamówienia.", "success")
    return _back()


@bp.route("/allegro/mapping/items/<int:item_id>/reviewed", methods=["POST"])
@login_required
def review_item(item_id):
    """Sztuka zdjeta recznie - pozycja znika z listy, stan sie nie zmienia."""
    with get_session() as db:
        item = db.get(OrderProduct, item_id)
        if item is None or item.match_source != offer_mapping.MATCH_UNRESOLVED:
            abort(404)
        item.match_source = offer_mapping.MATCH_REVIEWED
    flash("Oznaczono pozycję jako wyjaśnioną.", "success")
    return _back()


@bp.route("/products/sizes/<int:size_id>/codes", methods=["POST"])
@login_required
def add_size_code(size_id):
    with get_session() as db:
        product_size = db.get(ProductSize, size_id)
        if product_size is None:
            abort(404)
        product_id = product_size.product_id
        try:
            added = add_code(db, product_size, request.form.get("code"), source="manual")
        except ValueError as exc:
            flash(str(exc), "error")
        else:
            flash(
                "Dodano kod." if added else "Ten rozmiar ma już ten kod.",
                "success" if added else "info",
            )
    return redirect(url_for("products.product_detail", product_id=product_id))


@bp.route("/products/codes/<int:code_id>/delete", methods=["POST"])
@login_required
def delete_code(code_id):
    with get_session() as db:
        code = db.get(ProductSizeCode, code_id)
        if code is None:
            abort(404)
        product_id = code.product_size.product_id
        db.delete(code)
    flash("Usunięto kod.", "success")
    return redirect(url_for("products.product_detail", product_id=product_id))
