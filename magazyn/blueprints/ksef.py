"""Faktury zakupowe z KSeF: lista i przyjecie jako dostawa."""

from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..auth import login_required
from ..ksef_api import KsefError
from ..services.invoice_review import render_review, start_review
from ..services.ksef_deliveries import delivery_invoices, download_invoice, set_skipped

bp = Blueprint("ksef", __name__)


@bp.route("/deliveries/ksef")
@login_required
def invoices():
    show_all = request.args.get("all") == "1"
    return render_template("ksef_invoices.html", show_all=show_all, **delivery_invoices(show_all))


@bp.route("/deliveries/ksef/<ksef_number>", methods=["POST"])
@login_required
def review(ksef_number):
    try:
        invoice = download_invoice(ksef_number)
    except (KsefError, ValueError) as exc:
        flash(f"Nie można otworzyć faktury: {exc}", "error")
        return redirect(url_for("ksef.invoices"))
    if not invoice.rows:
        flash("Na tej fakturze nie ma towaru do przyjęcia.", "error")
        return redirect(url_for("ksef.invoices"))
    start_review(
        invoice.rows,
        invoice.number,
        invoice.supplier,
        total=invoice.total,
        other_lines=invoice.other_lines,
    )
    return render_review()


@bp.route("/deliveries/ksef/<ksef_number>/<any(skip, restore):action>", methods=["POST"])
@login_required
def change_visibility(ksef_number, action):
    set_skipped(ksef_number, action == "skip")
    flash("Faktura pominięta." if action == "skip" else "Faktura wróciła na listę.", "success")
    return redirect(url_for("ksef.invoices"))
