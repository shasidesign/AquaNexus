
import os

# Force an isolated test configuration BEFORE importing the application.
os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET"] = "aquasentinel-test-secret-for-pytest-2026"
os.environ["DEVICE_TOKEN_PEPPER"] = "aquasentinel-device-token-pepper-test-2026"
os.environ["MQTT_CALLBACK_SECRET"] = "aquanexus-mqtt-callback-secret-for-pytest-2026"
os.environ["MQTT_WORKER_PASSWORD"] = "aquanexus-mqtt-worker-password-for-pytest-2026"
os.environ["MQTT_MANAGEMENT_KEY"] = "test-scoped-connections-key"
os.environ["MQTT_MANAGEMENT_SECRET"] = "aquanexus-mqtt-management-secret-for-pytest-2026"
os.environ["ALLOW_BOOTSTRAP_ADMIN"] = "true"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.db import engine  # noqa: E402
from app.main import app, rate_limiter  # noqa: E402
from app.models import Base  # noqa: E402
from app.services.engines import registry  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    registry.clear()
    rate_limiter.reset()

    with TestClient(app) as c:
        yield c
