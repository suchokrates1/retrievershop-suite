"""Testy dla helperow shipment management agenta drukowania."""

from magazyn.services.print_agent_shipments import (
    build_receiver,
    build_sender,
    choose_package_dimensions,
    ensure_polish_phone_prefix,
    hydrate_receiver_from_checkout,
    is_receiver_ready,
    receiver_phone_digits,
    truncate_pickup_street,
)


def test_build_receiver_uses_pickup_point_address_for_point_delivery():
    order_data = {
        "delivery_fullname": "Beata Kornacka",
        "delivery_address": "ul. gen. Sylwestra Kaliskiego 25 lok. 47",
        "delivery_postcode": "01-476",
        "delivery_city": "Warszawa",
        "delivery_country_code": "PL",
        "delivery_point_id": "352854",
        "delivery_point_address": "Kaliskiego 39",
        "delivery_point_postcode": "01-485",
        "delivery_point_city": "Warszawa",
        "email": "buyer@allegromail.pl",
        "phone": "+48600700800",
    }

    receiver = build_receiver(order_data)

    assert receiver == {
        "name": "Beata Kornacka",
        "street": "Kaliskiego 39",
        "postalCode": "01-485",
        "city": "Warszawa",
        "countryCode": "PL",
        "email": "buyer@allegromail.pl",
        "phone": "+48600700800",
        "point": "352854",
    }


def test_choose_package_dimensions_gabaryt_a():
    dims = choose_package_dimensions([{"quantity": 2}, {"quantity": 3}])

    assert dims == {"length": 40, "width": 38, "height": 8}


def test_choose_package_dimensions_gabaryt_b():
    dims = choose_package_dimensions([{"quantity": 6}])

    assert dims == {"length": 40, "width": 38, "height": 19}


def test_build_receiver_truncates_long_pickup_point_street():
    order_data = {
        "delivery_fullname": "Monika Koleśnik",
        "delivery_address": "Andrukiewicza 11 m 36",
        "delivery_postcode": "15-204",
        "delivery_city": "Białystok",
        "delivery_country_code": "PL",
        "delivery_point_id": "AL042BI1",
        "delivery_point_address": "Piasta 140h/ Ks. Stanisława Andruszkiewicza",
        "delivery_point_postcode": "15-204",
        "delivery_point_city": "Białystok",
        "email": "buyer@allegromail.pl",
        "phone": "+48123456789",
    }

    long_street = order_data["delivery_point_address"]
    receiver = build_receiver(order_data)

    assert receiver["street"] == truncate_pickup_street(long_street)
    assert receiver["street"] == "Piasta 140h"
    assert len(receiver["street"]) <= 35
    assert receiver["point"] == "AL042BI1"


def test_truncate_pickup_street_leaves_short_address_unchanged():
    assert truncate_pickup_street("Kaliskiego 39") == "Kaliskiego 39"
    assert truncate_pickup_street("gen. Jana Kowalskiego 16") == "gen. Jana Kowalskiego 16"
    assert truncate_pickup_street("Inżynierska 81A") == "Inżynierska 81A"
    assert truncate_pickup_street("Drukarska 2") == "Drukarska 2"


def test_truncate_pickup_street_strips_leading_titles_and_keeps_house_number():
    assert (
        truncate_pickup_street("prof. dr. Mieczysława Michałowicza 12")
        == "Mieczysława Michałowicza 12"
    )
    assert (
        truncate_pickup_street("Płk. Franciszka Niepokólczyckiego 39A")
        == "Franciszka Niepokólczyckiego 39A"
    )
    assert (
        truncate_pickup_street("Generała Zygmunta Waltera-Jankego 96")
        == "Zygmunta Waltera-Jankego 96"
    )
    assert (
        truncate_pickup_street("Marszałka Edwarda Śmigłego-Rydza 32a")
        == "Edwarda Śmigłego-Rydza 32a"
    )
    assert (
        truncate_pickup_street("prof. dr. hab. inż. Mieczysława Michałowicza 12")
        == "Mieczysława Michałowicza 12"
    )
    assert (
        truncate_pickup_street("gen. dr. hab. inż. Jana Kowalskiego 16")
        == "Jana Kowalskiego 16"
    )


def test_truncate_pickup_street_drops_given_names_only_when_needed():
    assert (
        truncate_pickup_street("gen. Stanisława Franciszka Sosabowskiego 12")
        == "Franciszka Sosabowskiego 12"
    )


def test_build_receiver_uses_home_address_without_pickup_point():
    order_data = {
        "delivery_fullname": "Anna Nowak",
        "delivery_address": "Kurierska 10",
        "delivery_postcode": "00-001",
        "delivery_city": "Warszawa",
        "delivery_country_code": "PL",
        "email": "anna@test.pl",
        "phone": "700222333",
    }

    receiver = build_receiver(order_data)

    assert receiver == {
        "name": "Anna Nowak",
        "street": "Kurierska 10",
        "postalCode": "00-001",
        "city": "Warszawa",
        "countryCode": "PL",
        "email": "anna@test.pl",
        "phone": "+48700222333",
    }


def test_ensure_polish_phone_prefix_adds_plus_48_when_allegro_omits_it():
    assert ensure_polish_phone_prefix("700222333") == "+48700222333"
    assert ensure_polish_phone_prefix("48 500 600 700") == "+48500600700"
    assert ensure_polish_phone_prefix("0048500600700") == "+48500600700"
    assert ensure_polish_phone_prefix("+48 600 700 800") == "+48 600 700 800"
    assert ensure_polish_phone_prefix("") == ""
    assert ensure_polish_phone_prefix("123456789", country_code="DE") == "123456789"


def test_build_sender_prefixes_local_phone():
    class _Settings:
        def get(self, key):
            return {"SENDER_PHONE": "500600700"}.get(key)

    assert build_sender(_Settings())["phone"] == "+48500600700"


def test_receiver_phone_digits_strips_non_digits():
    assert receiver_phone_digits("+48 600 700 800") == "48600700800"
    assert receiver_phone_digits(None) == ""


def test_is_receiver_ready_complete_pickup():
    assert is_receiver_ready(
        {
            "delivery_fullname": "Beata Kornacka",
            "phone": "+48600700800",
            "delivery_point_id": "352854",
        }
    )


def test_is_receiver_ready_complete_home():
    assert is_receiver_ready(
        {
            "delivery_fullname": "Anna Nowak",
            "phone": "700222333",
            "delivery_address": "Kurierska 10",
            "delivery_city": "Warszawa",
            "delivery_postcode": "00-001",
        }
    )


def test_is_receiver_ready_false_without_phone():
    assert not is_receiver_ready(
        {
            "delivery_fullname": "Anna Nowak",
            "phone": "",
            "delivery_point_id": "ABC",
        }
    )


def test_is_receiver_ready_false_without_name():
    assert not is_receiver_ready(
        {
            "delivery_fullname": "",
            "delivery_company": "",
            "phone": "700222333",
            "delivery_point_id": "ABC",
        }
    )


def test_is_receiver_ready_accepts_company_instead_of_name():
    assert is_receiver_ready(
        {
            "delivery_fullname": "",
            "delivery_company": "Firma Sp. z o.o.",
            "phone": "700222333",
            "delivery_point_id": "ABC",
        }
    )


def test_hydrate_receiver_from_checkout_fills_empty_local_fields():
    order_data = {
        "delivery_fullname": "",
        "phone": "",
        "delivery_address": "",
        "delivery_city": "",
        "delivery_postcode": "",
        "delivery_point_id": "",
    }
    checkout = {
        "delivery": {
            "address": {
                "firstName": "DARIUSZ",
                "lastName": "ODZIEMCZYK",
                "phoneNumber": "+48111222333",
                "street": "Testowa 1",
                "city": "Krakow",
                "zipCode": "30-001",
                "countryCode": "PL",
            },
            "pickupPoint": {
                "id": "KRA01A",
                "name": "Paczkomat KRA01A",
                "address": {
                    "street": "Florianska 1",
                    "city": "Krakow",
                    "zipCode": "31-019",
                },
            },
        }
    }

    hydrate_receiver_from_checkout(order_data, checkout)

    assert order_data["delivery_fullname"] == "DARIUSZ ODZIEMCZYK"
    assert order_data["phone"] == "+48111222333"
    assert order_data["delivery_point_id"] == "KRA01A"
    assert order_data["delivery_point_address"] == "Florianska 1"
    assert is_receiver_ready(order_data)