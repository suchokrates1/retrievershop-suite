"""Ustaw haslo uzytkownika: ``python -m magazyn.set_password [login]``.

Haslo wpisuje sie w terminalu (niewidoczne), nie trafia do historii ani logow.
"""

import getpass
import sys

from werkzeug.security import generate_password_hash

from .db import get_session
from .models.users import User

DEFAULT_LOGIN = "kontakt@retrievershop.pl"
MIN_LENGTH = 12


def set_password(login: str, password: str) -> None:
    if len(password) < MIN_LENGTH:
        raise ValueError(f"Haslo musi miec co najmniej {MIN_LENGTH} znakow")
    with get_session() as db:
        user = db.query(User).filter_by(username=login).first()
        if user is None:
            raise ValueError(f"Nie ma konta {login}")
        user.password = generate_password_hash(password, salt_length=16)


def main(argv: list[str]) -> int:
    login = argv[1] if len(argv) > 1 else DEFAULT_LOGIN
    password = getpass.getpass(f"Nowe haslo dla {login}: ")
    if password != getpass.getpass("Powtorz haslo: "):
        print("Hasla sa rozne - nic nie zmieniono")
        return 1
    try:
        set_password(login, password)
    except ValueError as exc:
        print(f"{exc} - nic nie zmieniono")
        return 1
    print("Haslo zmienione")
    return 0


if __name__ == "__main__":
    from .factory import create_app

    with create_app().app_context():
        sys.exit(main(sys.argv))
