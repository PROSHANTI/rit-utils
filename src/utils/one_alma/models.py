import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymorphy3 import MorphAnalyzer  # type: ignore[import-untyped]

COLUMNS = (
    "№",
    "Артикул",
    "Наименование препарата",
    "Объём",
    "Годен до",
    "Цена TheOneAlma +10%",
    "Оптовая цена Emansi, ₽",
    "Средняя цена в магазинах, ₽",
)


@dataclass(frozen=True, slots=True, kw_only=True)
class NewProduct:
    position: int
    article: str
    name: str
    volume: str
    expiry: str
    central_bank_price: str
    wholesale_price: str
    market_price: str
    quantity: int = 2

    def to_cells(self) -> tuple[str, ...]:
        if not 1 <= self.position <= 999999 or not 1 <= self.quantity <= 1000:
            raise ValueError("Проверьте номер позиции и количество товаров.")
        if not self.article.strip() or not self.name.strip() or not self.volume.strip():
            raise ValueError("Укажите артикул, название и объём товара.")
        try:
            date_format = "%m.%Y" if "." in self.expiry else "%Y-%m"
            expiry = datetime.strptime(self.expiry, date_format).strftime("%m.%Y")
        except ValueError:
            raise ValueError("Укажите срок годности: месяц и год.") from None
        prices = tuple(self._format_price(value) for value in (self.central_bank_price, self.wholesale_price, self.market_price))
        return (str(self.position), self.article.strip(), self.name.strip(), self.volume.strip(), expiry, *prices)

    @staticmethod
    def _format_price(value: str) -> str:
        normalized = value.strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
        if normalized in ("", "—"):
            return "—"
        try:
            if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", normalized):
                raise InvalidOperation
            price = Decimal(normalized)
        except InvalidOperation:
            raise ValueError("Цена должна быть неотрицательным числом, не более двух знаков после запятой.") from None
        return f"{price:.2f}".replace(".", ",")


class ShipmentItem(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    article: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=300)
    volume: str = Field(min_length=1, max_length=64)
    expiry: str
    central_bank_price: str = ""
    wholesale_price: str = ""
    market_price: str = ""
    quantity: int = Field(strict=True, ge=1, le=1000)

    @field_validator("article", "name", "volume", mode="before")
    @classmethod
    def required_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("expiry")
    @classmethod
    def expiry_month(cls, value: str) -> str:
        try:
            return datetime.strptime(value, "%m.%Y" if "." in value else "%Y-%m").strftime("%m.%Y")
        except ValueError:
            raise ValueError("Укажите срок годности: месяц и год.") from None

    @field_validator("central_bank_price", "wholesale_price", "market_price")
    @classmethod
    def price(cls, value: str) -> str:
        return NewProduct._format_price(value)

    def to_product(self, position: int = 1) -> NewProduct:
        return NewProduct(position=position, **self.model_dump())


def product_key(cells: tuple[str, ...]) -> tuple[str, str, str]:
    """A delivery replenishes only the same article, volume and expiry month."""
    return cells[1].strip().casefold(), re.sub(r"\s+", "", cells[3]).casefold(), cells[4]


def shipment_fingerprint(products: list[NewProduct]) -> str:
    canonical = sorted([list(product.to_cells()[1:]) + [product.quantity] for product in products])
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ImportResult:
    added: int
    updated: int
    already_imported: bool = False


@dataclass(frozen=True, slots=True)
class ProductUnit:
    id: int
    number: int
    sold: bool
    written_off: bool = False


@dataclass(frozen=True, slots=True)
class Product:
    id: int
    cells: tuple[str, ...]
    units: tuple[ProductUnit, ...]
    showcase_quantity: int = 0

    @property
    def sold_count(self) -> int:
        return sum(unit.sold for unit in self.units)

    @property
    def available(self) -> int:
        return len(self.units) - self.sold_count - self.written_off_count

    @property
    def written_off_count(self) -> int:
        return sum(unit.written_off for unit in self.units)


def format_cents(value: int | None) -> str:
    if value is None:
        return "—"
    return f"{Decimal(value) / 100:,.2f}".replace(",", " ").replace(".", ",")


_customer_morphology = MorphAnalyzer(lang="ru")


def payment_customer_key(customer: str) -> str:
    return " ".join(customer.casefold().replace("ё", "е").split())


def payment_customer_group(customer: str, known_groups: Mapping[str, str]) -> str:
    key = payment_customer_key(customer)

    if saved_group := known_groups.get(key):
        return saved_group

    if key == "клиника":
        return "clinic"

    if key == "1":
        return "group-one"

    return _customer_name_group(key)


@dataclass(frozen=True, slots=True)
class Sale:
    id: int
    product_id: int
    cells: tuple[str, ...]
    customer: str
    quantity: int
    price_cents: int | None
    created_at: datetime
    cancelled_at: datetime | None
    paid: bool = False
    payment_group: str | None = None

    def summary_group(self, known_groups: Mapping[str, str]) -> str:
        return self.payment_group or payment_customer_group(self.customer, known_groups)

    @property
    def amount_cents(self) -> int | None:
        return None if self.price_cents is None else self.price_cents * self.quantity


@dataclass(frozen=True, slots=True)
class Writeoff:
    id: int
    product_id: int
    cells: tuple[str, ...]
    quantity: int
    comment: str
    created_at: datetime
    cancelled_at: datetime | None


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    id: int
    product_id: int
    created_at: datetime
    cells: tuple[str, ...]
    description: str
    customer: str = "—"
    quantity: str = "—"
    price: str = "—"
    amount: str = "—"
    sale_id: int | None = None
    cancelled: bool = False
    can_cancel: bool = False
    kind: str = ""
    comment: str = ""
    writeoff_id: int | None = None

    @property
    def values(self) -> tuple[str, ...]:
        return (
            self.created_at.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S"),
            f"{self.cells[1]}\n№ {self.cells[0]}",
            self.description,
            self.customer,
            self.quantity,
            self.price,
            self.amount,
        )


@dataclass(frozen=True, slots=True)
class Valuation:
    label: str
    total: Decimal
    sold: Decimal
    available: Decimal
    unpriced_total: int
    unpriced_sold: int
    unpriced_available: int

    @property
    def amounts(self) -> tuple[str, ...]:
        return tuple(f"{value:,.2f}".replace(",", " ").replace(".", ",") for value in (self.total, self.sold, self.available))

    @property
    def unpriced(self) -> tuple[int, ...]:
        return self.unpriced_total, self.unpriced_sold, self.unpriced_available


@dataclass(frozen=True, slots=True)
class Inventory:
    products: tuple[Product, ...]
    sales: tuple[Sale, ...] = ()
    history: tuple[HistoryEntry, ...] = ()
    writeoffs: tuple[Writeoff, ...] = ()

    @property
    def active_sales(self) -> tuple[Sale, ...]:
        return tuple(sale for sale in self.sales if sale.cancelled_at is None)

    @property
    def numbered_sales(self) -> tuple[tuple[int, Sale], ...]:
        return tuple(enumerate(self.active_sales, start=1))

    @property
    def sales_amount(self) -> str:
        return format_cents(sum(sale.amount_cents or 0 for sale in self.active_sales))

    @property
    def sales_unpriced(self) -> int:
        return sum(sale.quantity for sale in self.active_sales if sale.price_cents is None)

    @property
    def showcase_quantity(self) -> int:
        return sum(product.showcase_quantity for product in self.products)

    @property
    def showcased_products(self) -> int:
        return sum(product.showcase_quantity > 0 for product in self.products)

    @property
    def total(self) -> int:
        return sum(len(product.units) for product in self.products)

    @property
    def sold(self) -> int:
        return sum(product.sold_count for product in self.products)

    @property
    def available(self) -> int:
        return self.total - self.sold - self.written_off

    @property
    def written_off(self) -> int:
        return sum(product.written_off_count for product in self.products)

    @property
    def next_position(self) -> int:
        return max((int(product.cells[0]) for product in self.products), default=0) + 1

    def sorted_by(self, column: int, descending: bool = False) -> "Inventory":
        if not 0 <= column <= 10:
            raise ValueError("Неизвестная колонка сортировки")
        if column == 10:
            ordered = sorted(self.products, key=lambda product: product.written_off_count, reverse=descending)
        elif column == 9:
            ordered = sorted(self.products, key=lambda product: product.showcase_quantity, reverse=descending)
        elif column == 8:
            ordered = sorted(self.products, key=lambda product: product.sold_count, reverse=descending)
        elif column in (0, 5, 6, 7):
            priced = [product for product in self.products if product.cells[column] not in ("", "—")]
            unpriced = [product for product in self.products if product.cells[column] in ("", "—")]
            ordered = (
                sorted(priced, key=lambda product: Decimal(product.cells[column].replace(",", ".")), reverse=descending)
                + unpriced
            )
        elif column == 4:
            ordered = sorted(
                self.products, key=lambda product: datetime.strptime(product.cells[column], "%m.%Y"), reverse=descending
            )
        else:
            ordered = sorted(self.products, key=lambda product: self._natural_key(product.cells[column]), reverse=descending)
        return Inventory(tuple(ordered), self.sales, self.history, self.writeoffs)

    @property
    def valuations(self) -> tuple[Valuation, ...]:
        results = []
        for column, label in ((5, "Цена TheOneAlma +10%"), (6, "Оптовая цена Emansi"), (7, "Средняя цена в магазинах")):
            total, sold, written_off = Decimal(0), Decimal(0), Decimal(0)
            unpriced_total, unpriced_sold, unpriced_written_off = 0, 0, 0
            for product in self.products:
                raw_price = product.cells[column]
                if raw_price in ("", "—"):
                    unpriced_total += len(product.units)
                    unpriced_sold += product.sold_count
                    unpriced_written_off += product.written_off_count
                else:
                    price = Decimal(raw_price.replace(" ", "").replace(",", "."))
                    total += price * len(product.units)
                    sold += price * product.sold_count
                    written_off += price * product.written_off_count
            results.append(
                Valuation(
                    label,
                    total,
                    sold,
                    total - sold - written_off,
                    unpriced_total,
                    unpriced_sold,
                    unpriced_total - unpriced_sold - unpriced_written_off,
                )
            )
        return tuple(results)

    @staticmethod
    def _natural_key(value: str) -> tuple[str, ...]:
        return tuple(part.zfill(64) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", value))


@lru_cache(maxsize=2048)
def _customer_name_group(customer: str) -> str:
    group = "surname"

    for word in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", customer):
        variants = _customer_morphology.parse(word)
        singular = [variant for variant in variants if variant.tag.number == "sing"]
        variants = singular or variants
        name_score = max((variant.score for variant in variants if "Name" in variant.tag), default=0.0)
        surname_score = max((variant.score for variant in variants if "Surn" in variant.tag), default=0.0)
        patronymic_score = max((variant.score for variant in variants if "Patr" in variant.tag), default=0.0)

        if patronymic_score > max(name_score, surname_score):
            continue

        if surname_score > name_score:
            return "surname"

        if name_score > surname_score:
            group = "first-name"

    return group
