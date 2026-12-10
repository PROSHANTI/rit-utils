import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest

from src.main import application
from src.utils.one_alma.models import NewProduct
from src.utils.one_alma.repository import InventoryRepository

SUMMARY_PATH = "/one_alma/sales/summary"


@pytest.fixture
def product_data():
    return NewProduct(
        position=26,
        article="0029",
        name="Крем <тест>",
        volume="100 мл",
        expiry="05.2028",
        central_bank_price="100,25",
        wholesale_price="120",
        market_price="150",
        quantity=10,
    )


@pytest.fixture
def summary_web(authenticated_client, product_data, tmp_path, monkeypatch):
    repository = InventoryRepository(tmp_path / "one_alma.sqlite3")
    repository.add_product(product_data)
    monkeypatch.setattr(application.routes.one_alma, "repository", repository)
    page = authenticated_client.get("/one_alma")
    match = re.search(r'data-csrf-token="([^"]+)"', page.text)
    assert match is not None
    return authenticated_client, match.group(1), repository, repository.snapshot().products[-1]


def create_sale(client, csrf, product_id, *, buyer, quantity=1, price="112,34"):
    response = client.post(
        f"/one_alma/products/{product_id}/sales",
        data={
            "quantity": str(quantity),
            "customer": buyer,
            "unit_price": price,
            "request_id": str(uuid4()),
            "csrf_token": csrf,
        },
    )
    assert response.status_code == 200


def save_payment(client, csrf, sale_id, paid):
    return client.post(
        f"/one_alma/sales/{sale_id}/payment",
        data={"paid": "true" if paid else "false", "csrf_token": csrf},
    )


def test_new_sale_uses_the_receipt_fields_and_defaults_to_unpaid(summary_web, product_data, monkeypatch):
    client, csrf, repository, product = summary_web

    class SaleDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 4, 22, 30, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr("src.utils.one_alma.repository.datetime", SaleDatetime)
    create_sale(client, csrf, product.id, buyer="Клиника", quantity=2, price="87,65")
    sale = repository.snapshot().sales[0]
    repository.update_product(product.id, replace(product_data, name="Новое имя", central_bank_price="500"))

    response = client.get(SUMMARY_PATH)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["sales"] == [
        {
            "id": sale.id,
            "number": 1,
            "buyer": "Клиника",
            "product": "Крем <тест>",
            "quantity": 2,
            "unitCents": 8765,
            "date": "2026-12-05",
            "paid": False,
            "group": "clinic",
        }
    ]


def test_payment_persists_without_changing_stock_or_the_receipt(summary_web, monkeypatch):
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer="Анна", quantity=2)
    before = repository.snapshot()
    sale = before.sales[0]
    summary_before = client.get(SUMMARY_PATH).json()
    history_before = client.get("/one_alma/sales").json()

    paid = save_payment(client, csrf, sale.id, True)
    reopened = InventoryRepository(repository.database)
    monkeypatch.setattr(application.routes.one_alma, "repository", reopened)
    summary_paid = client.get(SUMMARY_PATH).json()
    after_payment = reopened.snapshot()
    history_after = client.get("/one_alma/sales").json()
    unpaid = save_payment(client, csrf, sale.id, False)
    summary_unpaid = client.get(SUMMARY_PATH).json()

    assert paid.status_code == unpaid.status_code == 200
    assert paid.json() == {"paid": True}
    assert unpaid.json() == {"paid": False}
    assert summary_paid["sales"] == [summary_before["sales"][0] | {"paid": True}]
    assert summary_unpaid == summary_before
    assert after_payment.products == before.products
    assert after_payment.history == before.history
    assert history_after == history_before
    with sqlite3.connect(repository.database) as connection:
        value, updated_at = connection.execute(
            "SELECT paid, payment_updated_at FROM one_alma_sales WHERE id = ?", (sale.id,)
        ).fetchone()
    assert value == 0
    assert datetime.fromisoformat(updated_at).utcoffset() is not None


def test_cancelled_sale_loses_its_summary_entry_and_does_not_pass_paid_status_to_the_next_sale(summary_web):
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer="Анна")
    cancelled_sale = repository.snapshot().sales[0]
    assert save_payment(client, csrf, cancelled_sale.id, True).status_code == 200

    cancellation = client.post(f"/one_alma/sales/{cancelled_sale.id}/cancel", data={"csrf_token": csrf})
    cancelled_payment = save_payment(client, csrf, cancelled_sale.id, False)
    summary_after_cancellation = client.get(SUMMARY_PATH).json()
    create_sale(client, csrf, product.id, buyer="Иванова")
    sales = client.get(SUMMARY_PATH).json()["sales"]

    assert cancellation.status_code == 200
    assert cancelled_payment.status_code == 404
    assert summary_after_cancellation == {"sales": []}
    assert len(sales) == 1
    assert sales[0]["id"] != cancelled_sale.id
    assert sales[0]["number"] == 1
    assert sales[0]["paid"] is False
    assert repository.snapshot().sales[0].cancelled_at is not None


@pytest.mark.parametrize(
    "buyer,expected_group",
    [
        ("Глеб", "first-name"),
        ("Роман", "first-name"),
        ("Матвей", "first-name"),
        ("Валентин", "first-name"),
        ("Константин", "first-name"),
        ("Марина", "first-name"),
        ("СЕМЁН", "first-name"),
        ("Ольге", "first-name"),
        ("Глеб Сергеевич", "first-name"),
        ("Иванова", "surname"),
        ("Александров", "surname"),
        ("Андреев", "surname"),
        ("Семёнов", "surname"),
        ("Ким", "surname"),
        ("Цой", "surname"),
        ("Шевченко", "surname"),
        ("Дюма", "surname"),
        ("Смирнова-Кузнецова", "surname"),
        ("Иванов Иван Петрович", "surname"),
        ("  ГЛЕБ   СЕМЁНОВ  ", "surname"),
        ("Иванова, Мария", "surname"),
        ("123", "surname"),
        ("Покупатель", "surname"),
    ],
)
def test_summary_classifies_customers_automatically(summary_web, buyer: str, expected_group: str) -> None:
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer=buyer)
    before = repository.snapshot()

    response = client.get(SUMMARY_PATH)

    assert response.status_code == 200
    record = response.json()["sales"][0]
    assert record["buyer"] == buyer.strip()
    assert record["group"] == expected_group
    assert before.sales[-1].payment_group == expected_group
    assert repository.snapshot() == before


def test_summary_preserves_saved_categories_and_does_not_modify_existing_database(summary_web):
    client, csrf, repository, product = summary_web
    for buyer in ("  КЛИНИКА  ", "1", "Анна", "Иванова", "Мария"):
        create_sale(client, csrf, product.id, buyer=buyer)
    target_sale = repository.snapshot().sales[-1]
    with sqlite3.connect(repository.database) as connection:
        connection.executemany(
            "UPDATE one_alma_sales SET payment_group = ? WHERE customer = ?",
            [("surname", "Анна"), ("first-name", "Иванова"), ("surname", "Мария")],
        )

    assert save_payment(client, csrf, target_sale.id, True).status_code == 200
    create_sale(client, csrf, product.id, buyer="Мария")
    with sqlite3.connect(repository.database) as connection:
        before = list(connection.iterdump())

    records = client.get(SUMMARY_PATH).json()["sales"]

    assert [(sale["number"], sale["buyer"], sale["group"]) for sale in records] == [
        (6, "Мария", "surname"),
        (5, "Мария", "surname"),
        (4, "Иванова", "first-name"),
        (3, "Анна", "surname"),
        (2, "1", "group-one"),
        (1, "КЛИНИКА", "clinic"),
    ]
    assert records[0]["paid"] is False and records[1]["paid"] is True
    assert repository.snapshot().sales[-1].payment_group == "surname"

    with sqlite3.connect(repository.database) as connection:
        assert list(connection.iterdump()) == before


@pytest.mark.parametrize("repeat_buyer", ["СЕМЁН", "  семен  "])
def test_saved_customer_group_survives_classifier_changes_and_is_reused_for_new_sales(summary_web, repeat_buyer: str) -> None:
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer="Семён")
    before = repository.snapshot()

    with patch("src.utils.one_alma.models._customer_name_group", return_value="surname") as classifier:
        records = client.get(SUMMARY_PATH).json()["sales"]
        create_sale(client, csrf, product.id, buyer=repeat_buyer)
        classifier.assert_not_called()
        create_sale(client, csrf, product.id, buyer="Новый покупатель")
        classifier.assert_called_once_with("новый покупатель")

    after = InventoryRepository(repository.database).snapshot()
    assert records[0]["group"] == "first-name"
    assert after.sales[0] == before.sales[0]
    assert [sale.payment_group for sale in after.sales] == ["first-name", "first-name", "surname"]


def test_legacy_sale_without_group_uses_saved_customer_group_without_rewriting_receipts(summary_web) -> None:
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer="Мария")
    create_sale(client, csrf, product.id, buyer="  МАРИЯ  ")

    with sqlite3.connect(repository.database) as connection:
        connection.execute("UPDATE one_alma_sales SET payment_group = NULL WHERE id = 1")
        connection.execute("UPDATE one_alma_sales SET payment_group = 'surname', paid = 1 WHERE id = 2")
        before = list(connection.iterdump())

    with patch("src.utils.one_alma.models._customer_name_group") as classifier:
        response = client.get(SUMMARY_PATH)

    assert response.status_code == 200
    assert [sale["group"] for sale in response.json()["sales"]] == ["surname", "surname"]
    classifier.assert_not_called()

    with sqlite3.connect(repository.database) as connection:
        assert list(connection.iterdump()) == before
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_payment_schema_migrates_existing_receipt_with_unpaid_default(summary_web):
    client, _, repository, product = summary_web
    repository.record_sale(product.id, 2, "Иванова", "0", str(uuid4()))
    repository.record_sale(product.id, 1, "Анна", "", str(uuid4()))
    with sqlite3.connect(repository.database) as connection:
        connection.execute("UPDATE one_alma_sales SET payment_group = NULL")

    before = repository.snapshot()
    with sqlite3.connect(repository.database) as connection:
        for column in ("paid", "payment_group", "payment_updated_at"):
            connection.execute(f"ALTER TABLE one_alma_sales DROP COLUMN {column}")

    response = client.get(SUMMARY_PATH)

    assert response.status_code == 200
    assert [(entry["number"], entry["unitCents"], entry["paid"]) for entry in response.json()["sales"]] == [
        (2, None, False),
        (1, 0, False),
    ]
    assert repository.snapshot() == before
    with sqlite3.connect(repository.database) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_rejected_payment_does_not_change_existing_or_create_unknown_sale(summary_web):
    client, csrf, repository, product = summary_web
    create_sale(client, csrf, product.id, buyer="1")
    before = repository.snapshot()

    rejected = save_payment(client, "wrong", before.sales[0].id, True)
    missing = save_payment(client, csrf, 99999, True)
    invalid = client.post(f"/one_alma/sales/{before.sales[0].id}/payment", data={"paid": "частично", "csrf_token": csrf})

    assert rejected.status_code == 403
    assert missing.status_code == 404
    assert invalid.status_code == 422
    assert repository.snapshot() == before


@pytest.mark.parametrize("method,path", [("GET", SUMMARY_PATH), ("POST", "/one_alma/sales/1/payment")])
def test_sales_summary_and_payment_require_authentication(client, method, path):
    response = client.request(method, path, follow_redirects=False)

    assert response.status_code in (303, 401)
