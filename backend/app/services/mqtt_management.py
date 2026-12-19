"""Best-effort private EMQX management calls; authz remains the revocation control."""
from urllib.parse import quote

import httpx

from ..config import get_settings


def disconnect_device_client(device_id) -> bool | None:
    settings = get_settings()
    if not settings.mqtt_management_key or not settings.mqtt_management_secret:
        return None
    client_id = f"aquanexus-device-{device_id}"
    try:
        response = httpx.delete(
            f"{settings.mqtt_management_url.rstrip('/')}/api/v5/clients/{quote(client_id, safe='')}",
            auth=(settings.mqtt_management_key, settings.mqtt_management_secret),
            timeout=3.0,
        )
        return response.status_code in (204, 404)
    except httpx.HTTPError:
        return False
