"""Safe local tests for external integration adapters, failure handling, and production config."""
from __future__ import annotations

from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from app.config import Settings
from app.main import validate_production_settings
from app.services import mqtt_management
from app.services.notification_providers import (
    ExpoPushProvider,
    ProviderUnavailable,
    SMSProvider,
    SMTPProvider,
)


def test_smtp_missing_configuration_fails_safely():
    cfg = Settings(smtp_host="", smtp_from_address="")
    result = SMTPProvider(cfg).send("op@example.test", "Alert", "Body")
    assert result.status == "permanent"
    assert result.failure_code == "provider_not_configured"


def test_smtp_refuses_plaintext_without_starttls_or_ssl():
    cfg = Settings(
        smtp_host="smtp.example.test",
        smtp_from_address="alerts@example.test",
        smtp_starttls=False,
        smtp_ssl=False,
    )
    mock_smtp = MagicMock()
    with patch("app.services.notification_providers.smtplib.SMTP", return_value=mock_smtp):
        result = SMTPProvider(cfg).send("op@example.test", "Alert", "Body")
    assert result.status == "permanent"
    assert result.failure_code == "smtp_tls_required"
    mock_smtp.send_message.assert_not_called()


def test_expo_push_handles_invalid_token_rate_limit_and_server_error():
    provider = ExpoPushProvider(Settings())

    with patch.object(provider, "_request", return_value={"data": {"status": "error", "details": {"error": "DeviceNotRegistered"}}}):
        res = provider.send("ExponentPushToken[invalid]", "Title", "Body", 1)
    assert res.status == "permanent"
    assert res.invalid_destination is True
    assert res.failure_code == "DeviceNotRegistered"

    with patch.object(provider, "_request", return_value={"data": {"status": "error", "details": {"error": "MessageRateExceeded"}}}):
        res2 = provider.send("ExponentPushToken[ok]", "Title", "Body", 2)
    assert res2.status == "retryable"
    assert res2.failure_code == "MessageRateExceeded"

    with patch.object(provider, "_request", side_effect=ProviderUnavailable("expo_http_503")):
        res3 = provider.send("ExponentPushToken[ok]", "Title", "Body", 3)
    assert res3.status == "retryable"
    assert res3.failure_code == "expo_http_503"


def test_expo_rejects_non_https_urls():
    with pytest.raises(ValueError, match="HTTPS"):
        Settings(expo_push_url="http://exp.host/--/api/v2/push/send")


def test_sms_provider_stub_fails_safely():
    res = SMSProvider().send("+10000000000", "Test")
    assert res.status == "permanent"
    assert res.failure_code == "sms_provider_not_configured"


def test_mqtt_management_handles_unconfigured_and_transport_errors(monkeypatch):
    monkeypatch.setattr(mqtt_management, "get_settings", lambda: Settings(mqtt_management_key="", mqtt_management_secret=""))
    assert mqtt_management.disconnect_device_client(uuid4()) is None

    monkeypatch.setattr(
        mqtt_management,
        "get_settings",
        lambda: Settings(mqtt_management_key="k", mqtt_management_secret="s" * 40, mqtt_management_url="http://broker:18083"),
    )
    with patch("app.services.mqtt_management.httpx.delete", side_effect=httpx.ConnectError("down")):
        assert mqtt_management.disconnect_device_client(uuid4()) is False


def test_validate_production_settings_enforces_distinct_secrets_and_no_bootstrap():
    base = dict(
        environment="production",
        jwt_secret="j" * 32,
        device_token_pepper="d" * 32,
        mqtt_callback_secret="c" * 32,
        mqtt_worker_password="w" * 32,
        mqtt_management_key="key",
        mqtt_management_secret="m" * 32,
        allow_bootstrap_admin=False,
    )
    validate_production_settings(Settings(**base))

    with pytest.raises(RuntimeError):
        validate_production_settings(Settings(**{**base, "jwt_secret": "short"}))
    with pytest.raises(RuntimeError):
        validate_production_settings(Settings(**{**base, "device_token_pepper": base["jwt_secret"]}))
    with pytest.raises(RuntimeError):
        validate_production_settings(Settings(**{**base, "allow_bootstrap_admin": True}))
