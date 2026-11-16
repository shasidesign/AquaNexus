import os

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["JWT_SECRET"] = "test-secret"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402
from app.services.engines import registry  # noqa: E402


@pytest.fixture()
def client():
    Base.metadata.drop_all(engine)
    registry.clear()
    with TestClient(app) as c:
        yield c
