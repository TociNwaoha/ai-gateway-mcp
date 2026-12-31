"""API keys: never written down, scoped to one account, and dead the moment they're revoked."""

import asyncio
import logging

import pytest
from conftest import PASSWORD, Customer, sse

from gateway import accounts, db, keys, limits
from gateway.app import app


def test_keys_passwords_and_sessions_are_never_written_down(customer, caplog):
    """Dump the whole database and every log line, and look for the secrets in them."""
    caplog.set_level(logging.DEBUG)
    customer.chat()
    customer.tool("make_image", prompt="a barn")
    customer.web.get("/api/keys")
    customer.api.get("/v1/media/nothing", headers={"Authorization": "Bearer " + customer.raw + "x"})
    stored, session = "\n".join(db.db().iterdump()), customer.web.cookies["session"]
    for secret in (customer.raw, session, PASSWORD):
        assert secret not in stored
        assert secret not in caplog.text
    assert keys.sha(customer.raw) in stored and keys.sha(session) in stored


def test_a_key_is_shown_once(customer):
    [listed] = customer.web.get("/api/keys").json()
    assert customer.raw.startswith(listed["prefix"]) and len(listed["prefix"]) == 9
    assert "hash" not in listed and customer.raw not in str(listed)


def test_a_revoked_key_or_a_paused_account_stops_at_once(customer):
    assert customer.chat().status_code == 200
    [listed] = customer.web.get("/api/keys").json()
    assert customer.web.delete(f"/api/keys/{listed['id']}").status_code == 200
    assert customer.chat().status_code == 401
    again = {"Authorization": "Bearer " + customer.web.post("/api/keys", json={"name": "k2"}).json()["key"]}
    assert customer.api.post("/v1/mcp", headers=again, json={}).status_code == 400
    db.run("update users set status='blocked'")
    assert customer.api.post("/v1/mcp", headers=again, json={}).status_code == 401
    assert customer.web.get("/api/me").status_code == 401


def test_nobody_can_revoke_someone_elses_key(customer, other):
    [listed] = customer.web.get("/api/keys").json()
    assert other.web.delete(f"/api/keys/{listed['id']}").status_code == 404
    assert customer.chat().status_code == 200


def test_a_bad_key_is_turned_away_before_the_body_is_read():
    async def receive():
        raise AssertionError("read the body")

    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"authorization", b"Bearer sk-no")],
        "client": ("1.2.3.4", 1),
        "server": ("x", 443),
    }
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 401 and b"invalid_api_key" in sent[1]["body"]


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "Bearer sk-wrong", "Basic abc", "Bearer ' or 1=1 --"])
def test_wrong_headers_are_refused(outside, header):
    assert outside.post("/v1/chat/completions", headers={"Authorization": header}, json={}).status_code == 401


def test_guessing_keys_is_slowed_down(outside):
    codes = [outside.post("/v1/mcp", headers={"Authorization": "Bearer sk-x"}).status_code for _ in range(61)]
    assert codes[:60] == [401] * 60 and codes[60] == 429


def test_a_daily_limit_holds(customer):
    limited = Customer("limited@example.com", daily_limit_usd=0.05)
    assert [limited.tool("make_image", prompt="x")[1] for _ in range(3)] == [False, False, True]
    assert "daily spending limit" in limited.tool("make_image", prompt="x")[0]
    assert not customer.tool("make_image", prompt="x")[1]


def test_twenty_keys_is_the_most(customer):
    made = [customer.web.post("/api/keys", json={"name": "k"}).status_code for _ in range(20)]
    assert made == [200] * 19 + [400]


def test_passwords_are_salted_and_slow():
    a, b = accounts.hash_pw("same"), accounts.hash_pw("same")
    assert a != b and accounts.check_pw("same", a) and not accounts.check_pw("Same", a)


def test_signing_in_says_the_same_for_an_unknown_email_and_a_wrong_password(customer):
    wrong = [
        customer.web.post("/api/login", json={"email": email, "password": "not-the-password"})
        for email in ("a@example.com", "nobody@example.com")
    ]
    assert wrong[0].status_code == wrong[1].status_code == 401 and wrong[0].json() == wrong[1].json()


def test_the_rate_limiter_keeps_counts_that_matter_when_flooded():
    limits.limit("fresh", 1, 60)
    limits.hits.update({f"old{i}": limits.deque([-9e9]) for i in range(limits.MOST_NAMES + 1)})
    limits.limit("x", 1, 60)
    assert len(limits.hits) == 2


def test_supplier_keys_stay_out_of_errors_and_logs(customer, supplier, caplog):
    import httpx

    for reply in (
        httpx.Response(500, text="SUPPLIERSECRET is over its limit"),
        httpx.Response(401, json={"error": {"message": "bad key SUPPLIERSECRET", "code": "bad_key"}}),
        httpx.Response(200, text=sse({"error": {"message": "SUPPLIERSECRET"}})),
    ):
        supplier(lambda r, reply=reply: reply)
        r = customer.chat()
        assert r.status_code == 502 and "SUPPLIERSECRET" not in r.text + str(r.headers)
    assert "[key]" in caplog.text and "SUPPLIERSECRET" not in caplog.text
    assert "SUPPLIERSECRET" not in "\n".join(db.db().iterdump())
