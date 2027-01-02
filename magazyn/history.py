from .auth import login_required
from flask import Blueprint, render_template, redirect, url_for, flash
from .services.order_labels import reprint_order_labels
from .services.print_agent_runtime import agent as label_agent

logger = label_agent.logger

bp = Blueprint("history", __name__)


@bp.route("/history")
@login_required
def print_history():
    printed = label_agent.storage.load_printed_orders()
    queue = label_agent.storage.load_queue()
    return render_template("history.html", printed=printed, queue=queue)


@bp.route("/history/reprint/<order_id>", methods=["POST"])
@login_required
def reprint_label(order_id):
    """Wydrukuj etykiete zamowienia jeszcze raz."""
    try:
        result = reprint_order_labels(order_id, label_agent)
        flash(result.message, result.category)
    except Exception as exc:
        logger.exception("Reprint failed for %s", order_id)
        flash(f"Błąd ponownego drukowania: {exc}", "error")
    return redirect(url_for(".print_history"))
