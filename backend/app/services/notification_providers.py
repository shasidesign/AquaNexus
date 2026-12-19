"""Strict-TLS SMTP and Expo Push adapters; no provider secret is logged."""
from __future__ import annotations

import json
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..config import Settings, get_settings


@dataclass(frozen=True)
class DeliveryResult:
    status: str  # accepted | delivered | retryable | permanent
    provider_reference: str | None = None
    failure_code: str | None = None
    invalid_destination: bool = False


class ProviderUnavailable(RuntimeError):
    pass


class SMTPProvider:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def send(self, recipient: str, subject: str, body: str) -> DeliveryResult:
        if not self.settings.smtp_host or not self.settings.smtp_from_address:
            return DeliveryResult("permanent", failure_code="provider_not_configured")
        message = EmailMessage()
        message["From"] = self.settings.smtp_from_address
        message["To"] = recipient
        message["Subject"] = subject[:120]
        message.set_content(body[:300])
        context = ssl.create_default_context()
        client = None
        try:
            if self.settings.smtp_ssl:
                client = smtplib.SMTP_SSL(self.settings.smtp_host, self.settings.smtp_port,
                    timeout=self.settings.smtp_timeout_seconds, context=context)
            else:
                client = smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port,
                                      timeout=self.settings.smtp_timeout_seconds)
                client.ehlo()
                if self.settings.smtp_starttls:
                    client.starttls(context=context)
                    client.ehlo()
                else:
                    return DeliveryResult("permanent", failure_code="smtp_tls_required")
            if self.settings.smtp_username:
                password = self.settings.smtp_password.get_secret_value() if self.settings.smtp_password else ""
                client.login(self.settings.smtp_username, password)
            refused = client.send_message(message)
            if refused:
                code = next(iter(refused.values()))[0]
                return self._recipient_rejection(code)
            # SMTP acceptance does not prove mailbox delivery.
            return DeliveryResult("accepted")
        except smtplib.SMTPRecipientsRefused as exc:
            code = next(iter(exc.recipients.values()))[0] if exc.recipients else None
            return self._recipient_rejection(code)
        except smtplib.SMTPAuthenticationError:
            return DeliveryResult("permanent", failure_code="smtp_authentication_failed")
        except smtplib.SMTPResponseException as exc:
            return DeliveryResult("retryable" if 400 <= exc.smtp_code < 500 else "permanent",
                                  failure_code=f"smtp_response_{int(exc.smtp_code)}")
        except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError, OSError, URLError):
            return DeliveryResult("retryable", failure_code="smtp_transport_error")
        finally:
            if client is not None:
                try:
                    client.quit()
                except Exception:
                    try:
                        client.close()
                    except Exception:
                        pass

    @staticmethod
    def _recipient_rejection(code) -> DeliveryResult:
        try:
            numeric_code = int(code)
        except (TypeError, ValueError):
            return DeliveryResult("permanent", failure_code="smtp_recipient_refused")
        status = "retryable" if 400 <= numeric_code < 500 else "permanent"
        return DeliveryResult(status, failure_code=f"smtp_recipient_{numeric_code}")


class ExpoPushProvider:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    def _request(self, url: str, payload: dict) -> dict:
        token = self.settings.expo_access_token.get_secret_value() if self.settings.expo_access_token else None
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(url, data=json.dumps(payload, separators=(",", ":")).encode(),
                          headers=headers, method="POST")
        try:
            with urlopen(request, timeout=self.settings.expo_timeout_seconds, context=ssl.create_default_context()) as response:
                if response.status < 200 or response.status >= 300:
                    raise ProviderUnavailable(f"expo_http_{response.status}")
                return json.loads(response.read(1024 * 1024))
        except HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                raise ProviderUnavailable(f"expo_http_{exc.code}") from exc
            raise ValueError(f"expo_http_{exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderUnavailable("expo_transport_error") from exc

    def send(self, token: str, title: str, body: str, alert_id: int) -> DeliveryResult:
        payload = {"to": token, "title": title[:120], "body": body[:300], "sound": "default",
                   "data": {"alertId": int(alert_id), "path": f"/alerts/{int(alert_id)}"}}
        try:
            response = self._request(self.settings.expo_push_url, payload)
        except ProviderUnavailable as exc:
            return DeliveryResult("retryable", failure_code=str(exc)[:80])
        except ValueError as exc:
            return DeliveryResult("permanent", failure_code=str(exc)[:80])
        ticket = (response.get("data") or {})
        if isinstance(ticket, list):
            ticket = ticket[0] if ticket else {}
        if ticket.get("status") == "ok":
            return DeliveryResult("accepted", provider_reference=ticket.get("id"))
        details = ticket.get("details") or {}
        code = str(details.get("error") or ticket.get("message") or "expo_rejected")[:80]
        if code == "DeviceNotRegistered":
            return DeliveryResult("permanent", failure_code=code, invalid_destination=True)
        if code in {"MessageRateExceeded", "ExpoServerError"}:
            return DeliveryResult("retryable", failure_code=code)
        return DeliveryResult("permanent", failure_code=code)

    def receipts(self, references: list[str]) -> dict[str, dict]:
        if not references:
            return {}
        response = self._request(self.settings.expo_receipt_url, {"ids": references[:100]})
        data = response.get("data") or {}
        return data if isinstance(data, dict) else {}


class SMSProvider:
    """Extension point only; no SMS transport is configured or claimed."""
    def send(self, *_args, **_kwargs) -> DeliveryResult:
        return DeliveryResult("permanent", failure_code="sms_provider_not_configured")
