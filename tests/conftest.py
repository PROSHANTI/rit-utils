from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from src.utils.one_alma.repository import InventoryRepository

project_root = Path(__file__).parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

os.environ.update(
    {
        "JWT_SECRET_KEY": "test_secret_key_for_jwt_tokens_12345",
        "PASSWORD": "test_password",
        "TOTP_SECRET": "TESTTOTP32CHARSSECRETFORTEST123456",
        "SEND_FROM": "test@example.com",
        "EMAIL_PASS": "test_password",
        "ADDR_TO": "recipient@example.com",
        "BCC_TO": "bcc@example.com",
    }
)

# Mock для отсутствующего модуля email_templates
# Создаем фиктивный модуль до импорта email_handler
if "src.utils.send_email.email_templates" not in sys.modules:
    from types import ModuleType

    def get_email_template():
        """Mock function for email template"""
        return "Добрый вечер!\n" "\n" "{body_cashless}" "{body_card}" "{body_qr}" "{body_cash}" "\n" "С уважением"

    email_templates_module = ModuleType("src.utils.send_email.email_templates")
    setattr(email_templates_module, "get_email_template", get_email_template)
    sys.modules["src.utils.send_email.email_templates"] = email_templates_module


@pytest.fixture
def one_alma_repository(tmp_path: Path) -> InventoryRepository:
    from src.utils.one_alma.repository import InventoryRepository

    return InventoryRepository(tmp_path / "one_alma.sqlite3")


@pytest.fixture
def populated_one_alma_repository(one_alma_repository: InventoryRepository) -> InventoryRepository:
    from src.utils.one_alma.models import NewProduct

    for position, article, name, volume, expiry, central_price, wholesale_price, market_price in (
        (1, "TEST-001", "Крем", "50 мл", "09.2028", "100,25", "200,10", "300"),
        (2, "TEST-002", "Лосьон", "100 мл", "04.2027", "305,50", "", "100"),
        (3, "TEST-003", "Тоник", "30 мл", "10.2028", "50,50", "", "200"),
    ):
        one_alma_repository.add_product(
            NewProduct(
                position=position,
                article=article,
                name=name,
                volume=volume,
                expiry=expiry,
                central_bank_price=central_price,
                wholesale_price=wholesale_price,
                market_price=market_price,
                quantity=2,
            )
        )

    return one_alma_repository


@pytest.fixture(scope="session")
def test_env():
    """Настройка тестового окружения"""
    yield


@pytest.fixture
def app(test_env):
    """Создание тестового FastAPI приложения"""
    from src.main import app

    return app


@pytest.fixture
def client(app):
    """Тестовый клиент FastAPI"""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def authenticated_client(app):
    with TestClient(app, base_url="https://testserver") as test_client:
        response = test_client.post(
            "/login",
            data={"password": "test_password"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        yield test_client


@pytest.fixture
def mock_request():
    """Мок объекта Request для FastAPI"""
    request = MagicMock(spec=Request)
    request.cookies = {}
    request.headers = {}
    return request


@pytest.fixture
def temp_file():
    """Временный файл для тестов"""
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        yield tmp.name
    try:
        os.unlink(tmp.name)
    except FileNotFoundError:
        pass


@pytest.fixture
def mock_smtp():
    """Мок для SMTP сервера"""
    with patch("smtplib.SMTP_SSL") as mock_smtp:
        mock_server = MagicMock()
        mock_smtp.return_value = mock_server
        yield mock_server


@pytest.fixture
def mock_subprocess():
    """Мок для subprocess (LibreOffice)"""
    with patch("subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stderr = ""
        yield mock_run


@pytest.fixture
def mock_pptx():
    """Мок для python-pptx"""
    with patch("pptx.Presentation") as mock_prs:
        mock_presentation = MagicMock()
        mock_slide = MagicMock()
        mock_shape = MagicMock()
        mock_text_frame = MagicMock()
        mock_paragraph = MagicMock()
        mock_run = MagicMock()

        mock_presentation.slides = [mock_slide]
        mock_slide.shapes = [mock_shape]
        mock_shape.has_text_frame = True
        mock_shape.text_frame = mock_text_frame
        mock_text_frame.paragraphs = [mock_paragraph]
        mock_paragraph.runs = [mock_run]
        mock_run.text = "placeholder_text"

        mock_prs.return_value = mock_presentation
        yield mock_presentation


@pytest.fixture
def mock_file_upload():
    """Мок для загружаемого файла"""
    mock_file = MagicMock()
    mock_file.file.read.return_value = b"test file content"
    mock_file.filename = "test.xlsx"
    return mock_file


@pytest.fixture(autouse=True)
def reset_auth_state(monkeypatch):
    """Каждый тест получает отдельный лимит входа и список отозванных токенов."""
    from src.auth.login import LoginThrottle, auth_service

    auth_service.revoked_tokens.clear()
    monkeypatch.setattr(auth_service, "login_throttle", LoginThrottle())
    yield
    auth_service.revoked_tokens.clear()


pytest_plugins = ("pytest_asyncio",)
