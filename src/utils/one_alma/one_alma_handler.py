import hashlib
import hmac
import logging
import sqlite3
from collections.abc import Callable
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from fastapi.templating import Jinja2Templates

from .excel_import import ExcelProductImporter
from .expiry import get_expiry_info
from .models import COLUMNS, Inventory, NewProduct, format_cents, payment_customer_key, product_key
from .pdf_export import InventoryPdfExporter, SalesPdfExporter
from .repository import InventoryRepository

logger = logging.getLogger(__name__)


class OneAlmaHandler:
    def __init__(self, repository: InventoryRepository | None = None) -> None:
        self.repository = repository or InventoryRepository()
        self.templates = Jinja2Templates(directory="templates")
        self.pdf = InventoryPdfExporter()
        self.sales_pdf = SalesPdfExporter()

    def page(self, request: Request) -> Response:
        try:
            inventory = self.repository.snapshot()
        except sqlite3.Error:
            logger.exception("Не удалось открыть учёт OneAlma")
            raise HTTPException(status_code=503, detail="Учёт временно недоступен. Попробуйте позже.") from None
        return self.templates.TemplateResponse(
            request,
            "one_alma.html",
            {
                "inventory": inventory,
                "columns": COLUMNS,
                "expiry_info": {product.id: get_expiry_info(product.cells[4]) for product in inventory.products},
                "csrf_token": self._csrf_token(request),
            },
            headers={"Cache-Control": "no-store"},
        )

    def set_sold(self, request: Request, unit_id: int, sold: bool, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            inventory = self.repository.set_sold(unit_id, sold)
        except LookupError:
            raise HTTPException(status_code=404, detail="Товар не найден") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось сохранить отметку продажи OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось сохранить продажу. Попробуйте позже.") from None
        return self._inventory_response(inventory)

    def record_sale(
        self, request: Request, product_id: int, quantity: int, customer: str, unit_price: str, request_id: str, csrf_token: str
    ) -> Response:
        self._check_csrf(request, csrf_token)
        return self._sale_change(lambda: self.repository.record_sale(product_id, quantity, customer, unit_price, request_id))

    def cancel_sale(self, request: Request, sale_id: int, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        return self._sale_change(lambda: self.repository.cancel_sale(sale_id))

    def record_writeoff(
        self, request: Request, product_id: int, quantity: int, comment: str, request_id: str, csrf_token: str
    ) -> Response:
        self._check_csrf(request, csrf_token)
        return self._sale_change(lambda: self.repository.record_writeoff(product_id, quantity, comment, request_id))

    def cancel_writeoff(self, request: Request, writeoff_id: int, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        return self._sale_change(lambda: self.repository.cancel_writeoff(writeoff_id))

    def sales_history(self) -> Response:
        try:
            inventory = self.repository.snapshot()
        except sqlite3.Error:
            logger.exception("Не удалось прочитать историю продаж OneAlma")
            raise HTTPException(status_code=503, detail="История продаж временно недоступна.") from None
        product_ids = {product.id for product in inventory.products}
        return JSONResponse(
            {
                "amount": inventory.sales_amount,
                "sold": sum(sale.quantity for sale in inventory.active_sales),
                "unpriced": inventory.sales_unpriced,
                "sales": [
                    {
                        "id": sale.id,
                        "number": number,
                        "product_id": sale.product_id,
                        "cells": sale.cells,
                        "customer": sale.customer or "Не указан",
                        "quantity": sale.quantity,
                        "price": format_cents(sale.price_cents),
                        "amount": format_cents(sale.amount_cents),
                        "created_at": sale.created_at.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S"),
                        "cancelled_at": None,
                        "can_cancel": sale.product_id in product_ids,
                    }
                    for number, sale in reversed(inventory.numbered_sales)
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    def sales_summary(self) -> Response:
        try:
            inventory = self.repository.snapshot()
        except sqlite3.Error:
            logger.exception("Не удалось прочитать сводку продаж OneAlma")
            raise HTTPException(status_code=503, detail="Сводка продаж временно недоступна.") from None
        moscow = ZoneInfo("Europe/Moscow")
        known_groups = {
            payment_customer_key(sale.customer): sale.payment_group
            for sale in inventory.sales
            if sale.payment_group is not None and sale.customer.strip()
        }
        return JSONResponse(
            {
                "sales": [
                    {
                        "id": sale.id,
                        "number": number,
                        "buyer": sale.customer,
                        "product": sale.cells[2],
                        "quantity": sale.quantity,
                        "unitCents": sale.price_cents,
                        "date": sale.created_at.astimezone(moscow).date().isoformat(),
                        "paid": sale.paid,
                        "group": sale.summary_group(known_groups),
                    }
                    for number, sale in reversed(inventory.numbered_sales)
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    def set_sale_payment(self, request: Request, sale_id: int, paid: bool, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            self.repository.set_sale_payment(sale_id, paid)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось обновить оплату OneAlma: продажа %s", sale_id)
            raise HTTPException(status_code=503, detail="Не удалось сохранить статус оплаты. Попробуйте позже.") from None
        return JSONResponse({"paid": paid}, headers={"Cache-Control": "no-store"})

    def _sale_change(self, operation: Callable[[], Inventory]) -> Response:
        try:
            inventory = operation()
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось сохранить операцию OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось сохранить операцию. Попробуйте позже.") from None
        return self._inventory_response(inventory)

    def history(self, product_id: int) -> Response:
        try:
            inventory = self.repository.snapshot()
        except sqlite3.Error:
            logger.exception("Не удалось прочитать историю OneAlma")
            raise HTTPException(status_code=503, detail="История временно недоступна.") from None
        product = next((product for product in inventory.products if product.id == product_id), None)
        if product is None:
            raise HTTPException(status_code=404, detail="Товар не найден.")
        sales = [sale for sale in inventory.active_sales if sale.product_id == product_id]
        return JSONResponse(
            {
                "sold": product.sold_count,
                "total": len(product.units),
                "written_off": product.written_off_count,
                "available": product.available,
                "showcase_quantity": product.showcase_quantity,
                "legacy_sold": max(0, product.sold_count - sum(sale.quantity for sale in sales)),
                "amount": format_cents(sum(sale.amount_cents or 0 for sale in sales)),
                "unpriced": sum(sale.quantity for sale in sales if sale.price_cents is None),
                "entries": [
                    {
                        "id": entry.id,
                        "values": entry.values,
                        "sale_id": entry.sale_id,
                        "writeoff_id": entry.writeoff_id,
                        "comment": entry.comment,
                        "cancelled": entry.cancelled,
                        "can_cancel": entry.can_cancel,
                    }
                    for entry in inventory.history
                    if entry.product_id == product_id
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    def set_product_count(
        self, request: Request, product_id: int, quantity: int, csrf_token: str, *, showcase: bool = False
    ) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            if showcase:
                inventory = self.repository.set_showcase_quantity(product_id, quantity)
            else:
                inventory = self.repository.set_sold_count(product_id, quantity)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось сохранить количество OneAlma: позиция %s", product_id)
            raise HTTPException(status_code=503, detail="Не удалось сохранить количество. Попробуйте позже.") from None
        return self._inventory_response(inventory)

    @staticmethod
    def _inventory_response(inventory: Inventory) -> JSONResponse:
        return JSONResponse(
            {
                "total": inventory.total,
                "sold": inventory.sold,
                "written_off": inventory.written_off,
                "available": inventory.available,
                "showcase_quantity": inventory.showcase_quantity,
                "showcased_products": inventory.showcased_products,
                "sales_amount": inventory.sales_amount,
                "sales_unpriced": inventory.sales_unpriced,
                "valuations": [
                    {"amounts": valuation.amounts, "unpriced": valuation.unpriced} for valuation in inventory.valuations
                ],
                "products": [
                    {
                        "id": product.id,
                        "cells": product.cells,
                        "sold": product.sold_count,
                        "written_off": product.written_off_count,
                        "available": product.available,
                        "showcase_quantity": product.showcase_quantity,
                        "expiry_status": get_expiry_info(product.cells[4]).status,
                        "units": [{"id": unit.id, "sold": unit.sold, "written_off": unit.written_off} for unit in product.units],
                    }
                    for product in inventory.products
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    def add_product(self, request: Request, product: NewProduct, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            self.repository.add_product(product)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Позиция с таким номером уже существует.") from None
        except sqlite3.Error:
            logger.exception("Не удалось добавить товар OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось добавить товар. Попробуйте позже.") from None
        return JSONResponse({"detail": "Товар добавлен"}, status_code=201)

    def update_product(self, request: Request, product_id: int, product: NewProduct, csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            self.repository.update_product(product_id, product)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Позиция с таким номером уже существует.") from None
        except sqlite3.Error:
            logger.exception("Не удалось изменить товар OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось изменить товар. Попробуйте позже.") from None
        return JSONResponse({"detail": "Товар изменён"})

    def delete_products(self, request: Request, product_ids: list[int], csrf_token: str) -> Response:
        self._check_csrf(request, csrf_token)
        try:
            self.repository.delete_products(product_ids)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось удалить товары OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось удалить товары. Попробуйте позже.") from None
        return JSONResponse({"detail": "Товары удалены"})

    @staticmethod
    def import_template() -> Response:
        return Response(
            ExcelProductImporter.template(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="one_alma_delivery.xlsx"', "Cache-Control": "no-store"},
        )

    def import_products(self, request: Request, file: UploadFile, csrf_token: str, fingerprint: str = "") -> Response:
        self._check_csrf(request, csrf_token)
        try:
            importer = ExcelProductImporter()
            shipment = importer.inspect(file.file.read(importer.max_file_size + 1), file.filename or "")
            if not fingerprint:
                preview = self.repository.preview_import(shipment.products, shipment.receipt_id)
                plan = {product_key(item["cells"]): item for item in preview.pop("rows")}
                for row in shipment.rows:
                    if not row["error"]:
                        key = (
                            str(row["article"]).strip().casefold(),
                            "".join(str(row["volume"]).split()).casefold(),
                            str(row["expiry"]),
                        )
                        item = plan[key]
                        row.update(
                            {field: item[field] for field in ("position", "before", "incoming", "after", "action", "error")}
                        )
                preview.update(
                    rows=shipment.rows,
                    fingerprint=shipment.fingerprint,
                    valid=shipment.valid and all(not row["error"] for row in shipment.rows),
                )
                return JSONResponse({"preview": preview}, headers={"Cache-Control": "no-store"})
            importer.require_valid(shipment)
            if fingerprint != shipment.fingerprint:
                raise ValueError("Файл изменился. Проверьте его ещё раз перед импортом.")
            result = self.repository.import_products(shipment.products, shipment.receipt_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="Не удалось согласовать поставку. Проверьте файл ещё раз.") from None
        except sqlite3.Error:
            logger.exception("Не удалось импортировать товары OneAlma")
            raise HTTPException(status_code=503, detail="Не удалось сохранить импорт. Попробуйте позже.") from None
        finally:
            file.file.close()
        detail = (
            "Эта поставка уже загружена. Остатки не изменены."
            if result.already_imported
            else f"Добавлено позиций: {result.added}. Пополнено позиций: {result.updated}."
        )
        return JSONResponse(
            {"detail": detail}, status_code=200 if result.already_imported else 201, headers={"Cache-Control": "no-store"}
        )

    def download_pdf(self, sort: int = 0, descending: bool = False) -> Response:
        try:
            content = self.pdf.export(self.repository.snapshot().sorted_by(sort, descending))
        except sqlite3.Error:
            logger.exception("Не удалось прочитать учёт OneAlma для PDF")
            raise HTTPException(status_code=503, detail="Учёт временно недоступен. Попробуйте позже.") from None
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": 'attachment; filename="one_alma.pdf"',
                "Cache-Control": "no-store",
            },
        )

    def download_sales_pdf(self, sale_id: int | None = None) -> Response:
        try:
            inventory = self.repository.snapshot()
            content = self.sales_pdf.export(inventory, sale_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except sqlite3.Error:
            logger.exception("Не удалось прочитать продажи OneAlma для PDF")
            raise HTTPException(status_code=503, detail="История продаж временно недоступна.") from None
        if sale_id is None:
            filename = "one_alma_sales.pdf"
        else:
            number = next(number for number, sale in inventory.numbered_sales if sale.id == sale_id)
            filename = f"one_alma_sale_{number}.pdf"
        return Response(
            content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @staticmethod
    def _check_csrf(request: Request, csrf_token: str) -> None:
        if not hmac.compare_digest(csrf_token.encode(), OneAlmaHandler._csrf_token(request).encode()):
            raise HTTPException(status_code=403, detail="Обновите страницу и повторите действие.")

    @staticmethod
    def _csrf_token(request: Request) -> str:
        session = request.cookies.get("JWT_REFRESH_TOKEN_COOKIE") or request.cookies.get("JWT_ACCESS_TOKEN_COOKIE")
        if not session:
            raise HTTPException(status_code=401, detail="Войдите в систему")
        return hmac.new(session.encode(), b"one-alma-sale", hashlib.sha256).hexdigest()
