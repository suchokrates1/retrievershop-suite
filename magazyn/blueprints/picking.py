"""Ekran zbierania zamowien z odczytem glosowym."""

from flask import Blueprint, current_app, jsonify, render_template, request, session

from ..auth import login_required
from ..db import get_session
from ..domain.products import find_by_barcode
from ..services import picking
from ..services.scanning import record_scan_event

bp = Blueprint("picking", __name__, url_prefix="/zbieranie")

SCAN_TYPE = "picking"


def _payload() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _text(data: dict, name: str) -> str:
    return str(data.get(name) or "").strip()


@bp.route("/")
@login_required
def picking_page():
    with get_session() as db:
        items = picking.picking_list(db)
    return render_template(
        "picking.html",
        items=items,
        barcode_mode="custom",
        wake_lock_default=True,
    )


@bp.route("/lista")
@login_required
def picking_items():
    with get_session() as db:
        return jsonify({"items": picking.picking_list(db)})


@bp.route("/skan", methods=["POST"])
@login_required
def picking_scan():
    """Rozpoznaj kod i zdejmij sztuke z listy, jesli jej szukamy."""
    barcode = _text(_payload(), "barcode")
    if not barcode:
        return jsonify({"error": "Brak kodu kreskowego"}), 400
    product = find_by_barcode(barcode)
    record_scan_event(
        SCAN_TYPE,
        barcode,
        product is not None,
        result_data=product,
        error_message=None if product else "Nie znaleziono produktu",
        user_id=session.get("user_id"),
        log=current_app.logger,
    )
    with get_session() as db:
        if product is None:
            return jsonify({"status": "unknown", "items": picking.picking_list(db)})
        key = picking.size_key(product["product_size_id"])
        order_id = picking.pick_item(db, key)
        return jsonify({
            "status": "picked" if order_id else "not_needed",
            "name": product["short_name"],
            "key": key,
            "order_id": order_id,
            "items": picking.picking_list(db),
        })


@bp.route("/recznie", methods=["POST"])
@login_required
def picking_manual():
    """Zdejmij sztuke bez skanowania (brak kodu albo powiazania z magazynem)."""
    key = _text(_payload(), "key")
    with get_session() as db:
        order_id = picking.pick_item(db, key) if key else None
        return jsonify({
            "status": "picked" if order_id else "not_needed",
            "key": key,
            "order_id": order_id,
            "items": picking.picking_list(db),
        })


@bp.route("/cofnij", methods=["POST"])
@login_required
def picking_undo():
    data = _payload()
    with get_session() as db:
        undone = picking.undo_pick(db, _text(data, "order_id"), _text(data, "key"))
        return jsonify({"undone": undone, "items": picking.picking_list(db)})
