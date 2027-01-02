import hashlib
import hmac
from functools import wraps

from flask import current_app, jsonify, redirect, request, session, url_for

from .db import get_session
from .models.users import User


def password_stamp(password_hash: str) -> str:
    """Odcisk hasla trzymany w sesji. Zmiana hasla zmienia odcisk."""
    key = str(current_app.secret_key).encode()
    return hmac.new(key, password_hash.encode(), hashlib.sha256).hexdigest()


def start_login(user: User) -> None:
    session["username"] = user.username
    session["auth"] = password_stamp(user.password)


def login_is_current() -> bool:
    """Czy sesja powstala przy obecnym hasle uzytkownika."""
    stamp = session.get("auth")
    if not stamp:
        return False
    with get_session() as db:
        user = db.query(User).filter_by(username=session.get("username")).first()
        return user is not None and hmac.compare_digest(
            stamp, password_stamp(user.password)
        )


def drop_stale_login() -> None:
    """Przed zadaniem: wyloguj sesje sprzed zmiany hasla."""
    if request.endpoint == "static" or "username" not in session:
        return
    if not login_is_current():
        session.pop("username", None)
        session.pop("auth", None)


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "username" not in session:
            # Skrypt strony nie zobaczylby przekierowania na formularz logowania
            if request.is_json:
                return jsonify({"error": "Sesja wygasła. Zaloguj się ponownie"}), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)

    return decorated_function
