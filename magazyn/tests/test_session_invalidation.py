"""Zmiana hasla musi wylogowac wszystkie wczesniejsze sesje."""

import pytest
from werkzeug.security import generate_password_hash

from magazyn import auth
from magazyn.db import get_session
from magazyn.models.users import User
from magazyn.set_password import set_password

LOGIN = "tester"
OLD, NEW = "testowe-stare-haslo", "testowe-nowe-haslo"
REAL_CHECK = auth.login_is_current


@pytest.fixture
def app_real(app, monkeypatch):
    monkeypatch.setattr("magazyn.auth.login_is_current", REAL_CHECK)
    with app.app_context():
        with get_session() as db:
            db.query(User).delete()
            db.add(User(username=LOGIN, password=generate_password_hash(OLD)))
    return app


def _login(app, password):
    client = app.test_client()
    client.post("/login", data={"username": LOGIN, "password": password})
    return client


def _logged_in(client):
    resp = client.get("/stocktake", follow_redirects=False)
    if resp.status_code == 302:
        assert "/login" in resp.location
        return False
    assert resp.status_code == 200
    return True


def test_zmiana_hasla_wylogowuje_stare_sesje(app_real):
    first, second = _login(app_real, OLD), _login(app_real, OLD)
    assert _logged_in(first) and _logged_in(second)
    set_password(LOGIN, NEW)
    assert not _logged_in(first)
    assert not _logged_in(second)
    assert not _logged_in(_login(app_real, OLD))
    assert _logged_in(_login(app_real, NEW))


def test_sesja_sprzed_wdrozenia_jest_odrzucana(app_real):
    client = app_real.test_client()
    with client.session_transaction() as sess:
        sess["username"] = LOGIN
    assert not _logged_in(client)


def test_usuniete_konto_traci_dostep(app_real):
    client = _login(app_real, OLD)
    with get_session() as db:
        db.query(User).delete()
    assert not _logged_in(client)


def test_websocket_odrzuca_stara_sesje(app_real):
    from magazyn.socketio_extension import socketio

    client = _login(app_real, OLD)
    assert socketio.test_client(app_real, flask_test_client=client).is_connected()
    set_password(LOGIN, NEW)
    assert not socketio.test_client(app_real, flask_test_client=client).is_connected()
