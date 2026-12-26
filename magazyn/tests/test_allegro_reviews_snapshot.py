"""Unit-ish tests for Allegro reviews snapshot helpers."""

from __future__ import annotations

from magazyn.services import allegro_reviews_snapshot as mod


def test_mask_login_client_prefix():
    assert mod._mask_login("Client:12345") == "Klient Allegro"
    assert mod._mask_login("Tom_Mur") == "Tom_Mur"


def test_stars_from_rates_avg():
    assert mod._stars_from_rates({"delivery": 5, "service": 4}) == 4.5
    assert mod._stars_from_rates({}) == 5.0


def test_normalize_comment_strips():
    assert mod._normalize_comment("  a   b  ") == "a b"


def test_komentarz_jako_obiekt_i_pomijanie_pustych(monkeypatch):
    comments = [
        {"text": ""},
        {"text": "Lekka ale mocna, polecam ", "language": "pl"},
        {"text": None},
        None,
        "Szybka dostawa, wszystko OK",
    ]
    ratings = [
        {"id": str(i), "comment": c, "buyer": {"login": f"kupujacy{i}"}, "recommended": True}
        for i, c in enumerate(comments)
    ]

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ratings": ratings}

    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: Response())
    reviews = mod.fetch_reviews_with_comments("token")
    assert [r["comment"] for r in reviews] == ["Lekka ale mocna, polecam", "Szybka dostawa, wszystko OK"]
