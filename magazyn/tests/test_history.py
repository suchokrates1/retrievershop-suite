from datetime import datetime

from magazyn.services import label_agent_integrations as integrations




def test_history_page_shows_reprint_form(app_mod, client, login, monkeypatch):
    ts = datetime(2023, 1, 2, 3, 4)
    item = {
        "order_id": "1",
        "printed_at": ts,
        "last_order_data": {"name": "N", "color": "C", "size": "S", "courier_code": "K"},
    }
    monkeypatch.setattr(
        app_mod.label_agent.storage, "load_printed_orders", lambda: [item]
    )
    monkeypatch.setattr(app_mod.label_agent.storage, "load_queue", lambda: [])
    resp = client.get("/history")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "/history/reprint/1" in html
    from flask import session as flask_session

    with client.session_transaction() as sess:
        with app_mod.app.test_request_context():
            for k, v in sess.items():
                flask_session[k] = v
            token = app_mod.app.jinja_env.globals["csrf_token"]()
    assert token in html
    assert ts.strftime("%d/%m/%Y %H:%M") in html
    assert "N" in html
    assert "C" in html
    assert "S" in html
    assert "K" in html


def test_reprint_route_uses_api(app_mod, client, login, monkeypatch):
    monkeypatch.setattr(app_mod.label_agent.storage, "load_queue", lambda: [])
    monkeypatch.setattr(
        integrations,
        "get_order_packages",
        lambda agent, oid: [{"package_id": "p1", "courier_code": "c1"}],
    )
    monkeypatch.setattr(
        integrations, "get_label", lambda agent, code, pid: ("data", "pdf")
    )
    called = {"n": 0}

    def fake_print(agent, data, ext, oid):
        called["n"] += 1

    monkeypatch.setattr(integrations, "print_label", fake_print)
    resp = client.post("/history/reprint/1")
    assert resp.status_code == 302
    assert called["n"] == 1


def test_reprint_logs_exception(app_mod, client, login, monkeypatch):
    def raise_error():
        raise RuntimeError("boom")

    monkeypatch.setattr(app_mod.label_agent.storage, "load_queue", raise_error)

    logged = {}

    class DummyLogger:
        def exception(self, msg, order_id):
            logged["msg"] = msg
            logged["order_id"] = order_id

    import importlib

    hist_mod = importlib.import_module("magazyn.history")
    monkeypatch.setattr(hist_mod, "logger", DummyLogger())

    resp = client.post("/history/reprint/9")
    assert resp.status_code == 302
    assert logged == {"msg": "Reprint failed for %s", "order_id": "9"}
    with client.session_transaction() as sess:
        msgs = sess.get("_flashes")
    assert any("Błąd ponownego drukowania" in m for _, m in msgs)
