"""Every test gets an empty database, an empty media folder and no supplier keys."""

import json
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway import config, db, ledger, limits, media, suppliers
from gateway.app import app

PNG = media.picture("a photo", 0, 8, 8)
PASSWORD = "long-enough-pw"
SURE = {"user_confirmed": True}


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    db.close()
    limits.hits.clear()
    suppliers.health.clear()
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "MEDIA_DIR", str(tmp_path / "media"))
    monkeypatch.setattr(config, "SECURE_COOKIES", False)  # the test client speaks http
    for _, var in suppliers.SUPPLIERS.values():
        monkeypatch.delenv(var, raising=False)
    yield
    db.close()


class Customer:
    """A signed-in browser, an API key, and an agent using that key."""

    def __init__(self, email="a@example.com", **key):
        self.web = TestClient(app, headers={"x-app": "1"})
        r = self.web.post("/api/signup", json={"email": email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        self.id = db.one("select id from users where email=?", email)["id"]
        self.raw = self.web.post("/api/keys", json={"name": "k", **key}).json()["key"]
        self.key = {"Authorization": "Bearer " + self.raw}
        self.api = TestClient(app, headers=self.key)

    @property
    def available(self):
        return ledger.balance(self.id)["available"]

    def fund(self, usd):
        with db.tx() as c:
            ledger.credit(c, self.id, "deposit", int(usd * config.NANO), secrets.token_hex(4))

    def chat(self, **kw):
        body = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 100, **kw}
        return self.api.post("/v1/chat/completions", json=body)

    def rpc(self, method, **params):
        return self.api.post("/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})

    def tool(self, name, **args):
        """What the agent reads back, and whether it was an error."""
        result = self.rpc("tools/call", name=name, arguments=args).json()["result"]
        return result["content"][-1]["text"], bool(result.get("isError"))

    def photo(self):
        return self.api.post("/v1/media", content=PNG).json()["id"]


@pytest.fixture
def customer():
    return Customer()


@pytest.fixture
def other():
    return Customer("b@example.com")


@pytest.fixture
def outside():
    """Someone with no key and no session."""
    return TestClient(app)


@pytest.fixture
def supplier(monkeypatch):
    """Replace the suppliers' servers with a function, and connect both."""

    def connect(handler):
        for _, var in suppliers.SUPPLIERS.values():
            monkeypatch.setenv(var, "SUPPLIERSECRET")
        monkeypatch.setattr(suppliers, "client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    return connect


def sse(*events):
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events)


def said(text):
    return {"choices": [{"delta": {"content": text}}]}


USAGE = {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7}}
