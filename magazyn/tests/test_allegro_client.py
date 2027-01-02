"""Jedna funkcja zadan Allegro: odswiezanie tokenu i ponawianie."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest
import requests

from magazyn.allegro_api import auth
from magazyn.allegro_api.client import allegro_request
from magazyn.allegro_api.messaging import send_thread_message
from magazyn.allegro_api.tokens import renew_access_token
from magazyn.env_tokens import update_allegro_tokens
from magazyn.settings_store import settings_store


class FakeResponse:
    def __init__(self, status_code, data=None):
        self.status_code = status_code
        self.headers = {}
        self._data = data or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self._data


@pytest.fixture
def http(monkeypatch):
    """Kolejne odpowiedzi serwera i zapis wyslanych zadan."""
    calls = []
    answers = []

    def handler(method):
        def send(url, **kwargs):
            calls.append((method, url, kwargs))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return send

    for name in ("get", "post", "put", "patch", "delete"):
        monkeypatch.setattr(requests, name, handler(name))
    monkeypatch.setattr("magazyn.allegro_api.core.time.sleep", lambda _s: None)
    calls_and_answers = type("Http", (), {"calls": calls, "answers": answers})
    return calls_and_answers


@pytest.fixture
def refreshes(monkeypatch):
    used = []

    def refresh(refresh_token):
        used.append(refresh_token)
        return {"access_token": "nowy", "refresh_token": "nowy-refresh", "expires_in": 3600}

    monkeypatch.setattr(auth, "refresh_token", refresh)
    return used


def _bearer(call):
    return call[2]["headers"]["Authorization"]


def test_401_odswieza_token_i_powtarza_zadanie(http, refreshes, allegro_tokens):
    allegro_tokens("stary", "refresh")
    http.answers += [FakeResponse(401), FakeResponse(200, {"ok": True})]

    assert allegro_request("GET", "/x", endpoint="x").json() == {"ok": True}

    assert [_bearer(call) for call in http.calls] == ["Bearer stary", "Bearer nowy"]
    assert refreshes == ["refresh"]
    assert settings_store.get("ALLEGRO_REFRESH_TOKEN") == "nowy-refresh"


def test_401_po_odswiezeniu_nie_zapetla_sie(http, refreshes, allegro_tokens):
    allegro_tokens("stary", "refresh")
    http.answers += [FakeResponse(401), FakeResponse(401)]

    with pytest.raises(requests.HTTPError):
        allegro_request("GET", "/x", endpoint="x")
    assert len(refreshes) == 1


def test_403_nie_zuzywa_tokenu_odswiezania(http, refreshes, allegro_tokens):
    allegro_tokens("dobry", "refresh")
    http.answers.append(FakeResponse(403))

    with pytest.raises(requests.HTTPError):
        allegro_request("GET", "/x", endpoint="x")
    assert refreshes == []


def test_nieudane_odswiezenie_oddaje_blad_401(http, monkeypatch, allegro_tokens):
    allegro_tokens("stary", "refresh")
    monkeypatch.setattr(auth, "refresh_token", lambda _r: (_ for _ in ()).throw(ValueError("nie")))
    http.answers.append(FakeResponse(401))

    with pytest.raises(requests.HTTPError) as error:
        allegro_request("GET", "/x", endpoint="x")
    assert error.value.response.status_code == 401


@pytest.mark.parametrize(
    "lost", [requests.ReadTimeout(), requests.ConnectionError(), FakeResponse(502)]
)
def test_wiadomosc_nie_wysyla_sie_drugi_raz(http, allegro_tokens, lost):
    """Po zerwanym polaczeniu Allegro moglo juz doreczyc wiadomosc."""
    allegro_tokens("token", "refresh")
    http.answers += [lost, FakeResponse(200)]

    with pytest.raises(requests.RequestException):
        send_thread_message("token", "watek", "Dzien dobry")
    assert len(http.calls) == 1


@pytest.mark.parametrize("not_sent", [requests.ConnectTimeout(), FakeResponse(429)])
def test_wiadomosc_ktora_nie_dotarla_jest_ponawiana(http, allegro_tokens, not_sent):
    allegro_tokens("token", "refresh")
    http.answers += [not_sent, FakeResponse(200, {"id": "1"})]

    assert send_thread_message("token", "watek", "Dzien dobry") == {"id": "1"}


def test_zadanie_powtarzalne_ponawia_po_zerwaniu(http, allegro_tokens):
    allegro_tokens("token", "refresh")
    http.answers += [requests.ReadTimeout(), FakeResponse(200)]

    allegro_request("POST", "/x", endpoint="x", json={"commandId": "1"}, repeatable=True)
    assert len(http.calls) == 2


def test_naglowki_typu_tresci(http, allegro_tokens):
    allegro_tokens("token", "refresh")
    http.answers += [FakeResponse(200), FakeResponse(200)]

    allegro_request("GET", "/x", endpoint="x")
    allegro_request("POST", "/x", endpoint="x", json={})

    assert "Content-Type" not in http.calls[0][2]["headers"]
    assert http.calls[1][2]["headers"]["Content-Type"].endswith("public.v1+json")


def test_watki_odswiezaja_token_raz(allegro_tokens, monkeypatch):
    allegro_tokens("stary", "refresh")
    used = []

    def slow_refresh(refresh_token):
        used.append(refresh_token)
        time.sleep(0.1)
        return {"access_token": "nowy", "refresh_token": "nowy-refresh"}

    monkeypatch.setattr(auth, "refresh_token", slow_refresh)
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(renew_access_token("stary")))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results == ["nowy"] * 4
    assert used == ["refresh"]


_WORKER = """
import sys, time
from magazyn import db
from magazyn.allegro_api import auth, tokens

db.configure_engine()
def refresh(value):
    print("REFRESH", value)
    time.sleep(1)
    return {"access_token": "nowy", "refresh_token": "nowy-refresh"}
auth.refresh_token = refresh
print("TOKEN", tokens.renew_access_token("stary"))
"""


def test_postgres_workery_odswiezaja_token_raz(postgres, tmp_path):
    """Dwa odswiezenia tym samym tokenem uniewaznilyby autoryzacje Allegro."""
    update_allegro_tokens("stary", "refresh", 3600)
    env = {**os.environ, "DB_PATH": str(tmp_path / "x.db")}
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", _WORKER],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for _ in range(3)
    ]
    output = []
    for worker in workers:
        out, err = worker.communicate(timeout=60)
        assert worker.returncode == 0, err
        output += out.split("\n")

    assert output.count("TOKEN nowy") == 3
    assert output.count("REFRESH refresh") == 1
