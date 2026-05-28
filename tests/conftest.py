import os
import tempfile

try:
    import pytest
except ModuleNotFoundError:  # pragma: no cover - import safety for stdlib unittest discovery.
    pytest = None
try:
    from fastapi.testclient import TestClient
except ModuleNotFoundError:  # pragma: no cover - exercised only when optional deps are absent.
    TestClient = None


if pytest is not None:
    @pytest.fixture
    def client():
        if TestClient is None:
            pytest.skip("FastAPI test dependencies are not installed")
        from app.main import create_app

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            app = create_app(db_path=path)
            with TestClient(app) as test_client:
                yield test_client
        finally:
            if os.path.exists(path):
                os.remove(path)


def unwrap(resp):
    assert resp.status_code < 400, resp.text
    body = resp.json()
    assert body["success"] is True, body
    return body["data"]
