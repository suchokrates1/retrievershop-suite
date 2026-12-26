"""Haslo administratora: brak stalej w kodzie i bezpieczna zmiana."""

import secrets

import pytest
from werkzeug.security import check_password_hash, generate_password_hash

from magazyn import set_password as cli
from magazyn.db import create_default_user_if_needed, get_session
from magazyn.models.users import User

LOGIN = "kontakt@retrievershop.pl"


def _random_value():
    return secrets.token_urlsafe(24)


def _hash():
    with get_session() as db:
        return db.query(User).filter_by(username=LOGIN).one().password


def _clear():
    with get_session() as db:
        db.query(User).delete()


def test_nowe_konto_bierze_haslo_ze_srodowiska(app, monkeypatch):
    with app.app_context():
        _clear()
    value = _random_value()
    monkeypatch.setenv("ADMIN_PASSWORD", value)
    create_default_user_if_needed(app)
    with app.app_context():
        assert check_password_hash(_hash(), value)


def test_zmiana_loginu_nie_rusza_hasla(app):
    old = generate_password_hash(_random_value())
    with app.app_context():
        _clear()
        with get_session() as db:
            db.add(User(username="admin", password=old))
    create_default_user_if_needed(app)
    with app.app_context():
        assert _hash() == old


def test_zmiana_hasla(app):
    value = _random_value()
    with app.app_context():
        _clear()
        with get_session() as db:
            db.add(User(username=LOGIN, password="x"))
        cli.set_password(LOGIN, value)
        assert check_password_hash(_hash(), value)
        with pytest.raises(ValueError):
            cli.set_password(LOGIN, "krotkie")
        with pytest.raises(ValueError):
            cli.set_password("obcy", value)
        assert check_password_hash(_hash(), value)
