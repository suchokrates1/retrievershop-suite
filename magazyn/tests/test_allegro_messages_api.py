"""Wiadomosci, dyskusje i zalaczniki: jakie zadania ida do Allegro."""

from __future__ import annotations

import pytest

from magazyn.allegro_api import attachments, messaging
from magazyn.allegro_api.client import JSON_BETA, JSON_PUBLIC
from magazyn.tests.test_allegro_client import FakeResponse, http  # noqa: F401

API = "https://api.allegro.pl"


def _page(key, count):
    return FakeResponse(200, {key: [{"id": str(number)} for number in range(count)]})


@pytest.mark.parametrize(
    "fetch, key, path",
    [
        (messaging.fetch_discussions, "issues", "/sale/issues"),
        (messaging.fetch_message_threads, "threads", "/messaging/threads"),
    ],
)
def test_lista_zbiera_wszystkie_strony(http, fetch, key, path):  # noqa: F811
    http.answers.extend([_page(key, 20), _page(key, 20), _page(key, 3)])
    assert len(fetch("t")[key]) == 43
    assert [call[2]["params"]["offset"] for call in http.calls] == [0, 20, 40]
    assert {call[1] for call in http.calls} == {API + path}


def test_sprawy_konczy_na_limicie(http):  # noqa: F811
    http.answers.extend([_page("issues", 100), _page("issues", 100)])
    assert len(messaging.fetch_discussion_issues("t", limit=150)["issues"]) == 150
    assert len(http.calls) == 2


def test_rozmowy_nie_przekraczaja_limitu_api(http):  # noqa: F811
    http.answers.extend([FakeResponse(200, {"chat": [1]}), FakeResponse(200, {"messages": [1]})])
    assert messaging.fetch_discussion_chat("t", "i1", limit=500) == {"chat": [1]}
    assert messaging.fetch_thread_messages("t", "w1", limit=500) == {"messages": [1]}
    (_, chat_url, chat), (_, thread_url, thread) = http.calls
    assert chat_url.endswith("/sale/issues/i1/chat") and chat["params"] == {"limit": 100}
    assert thread_url.endswith("/messaging/threads/w1/messages")
    assert thread["params"] == {"limit": 20}
    assert chat["headers"]["Accept"] == JSON_BETA
    assert thread["headers"]["Accept"] == JSON_PUBLIC


def test_wyslanie_wiadomosci(http):  # noqa: F811
    http.answers.extend([FakeResponse(201, {"id": "m"}) for _ in range(3)])
    messaging.send_new_message("t", "kupujacy", "z1", "Hej", ["a1"])
    messaging.send_thread_message("t", "w1", "Hej")
    messaging.send_discussion_message("t", "i1", "Hej", ["a2"])
    assert [(method, url.removeprefix(API), kwargs["json"]) for method, url, kwargs in http.calls] == [
        ("post", "/messaging/messages", {
            "recipient": {"login": "kupujacy"}, "order": {"id": "z1"}, "text": "Hej",
            "attachments": [{"id": "a1"}],
        }),
        ("post", "/messaging/threads/w1/messages", {"text": "Hej", "attachments": []}),
        ("post", "/sale/issues/i1/message", {
            "text": "Hej", "type": "REGULAR", "attachments": [{"id": "a2"}],
        }),
    ]


def _threads(*logins):
    return FakeResponse(200, {
        "threads": [{"id": f"w-{login}", "interlocutor": {"login": login}} for login in logins]
    })


def test_watek_po_loginie(http):  # noqa: F811
    http.answers.extend([_threads(*[f"inny{n}" for n in range(20)]), _threads("Client:Kupujacy")])
    assert messaging.find_thread_id_for_login("t", " kupujacy ") == "w-Client:Kupujacy"
    http.answers.append(_threads("inny"))
    assert messaging.find_thread_id_for_login("t", "nieznany") is None
    assert messaging.find_thread_id_for_login("t", "") is None
    assert len(http.calls) == 3


def test_szukanie_watku_ma_koniec(http):  # noqa: F811
    http.answers.extend([_threads(*["inny"] * 20) for _ in range(10)])
    assert messaging.find_thread_id_for_login("t", "nieznany") is None
    assert len(http.calls) == 10


@pytest.mark.parametrize(
    "send, path, declaration",
    [
        (attachments.upload_attachment_complete, "/messaging/message-attachments",
         {"filename": "a.png", "size": 3}),
        (attachments.upload_issue_attachment_complete, "/sale/issues/attachments",
         {"fileName": "a.png", "size": 3}),
    ],
)
def test_zalacznik_to_deklaracja_i_plik(http, send, path, declaration):  # noqa: F811
    http.answers.extend([FakeResponse(201, {"id": "z9"}), FakeResponse(200, {"id": "z9"})])
    assert send("t", "a.png", b"abc", "image/png") == "z9"
    (first, first_url, first_args), (second, second_url, second_args) = http.calls
    assert (first, first_url, first_args["json"]) == ("post", API + path, declaration)
    assert (second, second_url, second_args["data"]) == ("put", f"{API}{path}/z9", b"abc")
    assert second_args["headers"]["Content-Type"] == "image/png"


@pytest.mark.parametrize(
    "download, path",
    [
        (attachments.download_attachment, "/messaging/message-attachments/z9"),
        (attachments.download_issue_attachment, "/sale/issues/attachments/z9"),
    ],
)
def test_pobranie_zalacznika(http, download, path):  # noqa: F811
    answer = FakeResponse(200)
    answer.content = b"plik"
    http.answers.append(answer)
    assert download("t", "z9") == b"plik"
    assert http.calls[0][1] == API + path
    assert http.calls[0][2]["headers"]["Accept"] == "*/*"
