"""Balances: nobody spends more than they have, nobody pays twice, and history can't be rewritten."""

import asyncio
import json
import sqlite3

import httpx
import pytest
from conftest import PNG, USAGE, said, sse
from fastapi.testclient import TestClient

from gateway import config, db, ledger, signing
from gateway.app import PRICE_IN, PRICE_OUT, app
from gateway.errors import Denied


def test_the_charge_is_what_was_used(customer):
    before = customer.available
    u = customer.chat().json()["usage"]
    spent = u["prompt_tokens"] * PRICE_IN + u["completion_tokens"] * PRICE_OUT
    assert ledger.balance(customer.id) == {"posted": before - spent, "held": 0, "available": before - spent}


def test_many_holds_cannot_overdraw(customer):
    each, held = config.NANO // 10, 0
    for _ in range(50):
        try:
            ledger.reserve(customer.id, "demo-image", each)
            held += 1
        except Denied as e:
            assert e.code == "insufficient_credit"
    assert held == 10 and customer.available == 0


def test_requests_at_the_same_moment_cannot_overdraw(customer):
    big = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 8000}

    async def go():
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t", headers=customer.key) as c:
            return await asyncio.gather(*(c.post("/v1/chat/completions", json=big) for _ in range(100)))

    assert {r.status_code for r in asyncio.run(go())} <= {200, 402}
    assert customer.available >= 0 and ledger.balance(customer.id)["held"] == 0


def test_a_request_settles_once(customer):
    rid = ledger.reserve(customer.id, "demo-image", 1000)
    assert ledger.finish(rid, "settled", 600)["charge"] == 600
    assert ledger.finish(rid, "settled", 900)["charge"] == 600
    assert ledger.finish(rid, "released")["status"] == "settled"
    assert customer.available == config.SIGNUP_CREDIT - 600


def test_a_charge_never_passes_the_hold(customer):
    assert ledger.finish(ledger.reserve(customer.id, "demo-image", 1000), "settled", 5000)["charge"] == 1000


@pytest.mark.parametrize("sql", ["update ledger set amount=9", "delete from ledger"])
def test_the_ledger_cannot_be_rewritten(customer, sql):
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.run(sql)


def test_the_platform_cap_stops_everyone(customer, monkeypatch):
    monkeypatch.setattr(config, "PLATFORM_DAILY_CAP", 1000)
    assert customer.chat().status_code == 503


# ---------- suppliers ----------
def test_a_failure_is_free_and_moves_to_the_next_supplier(customer, supplier):
    asked = []

    def answer(r):
        asked.append(r.url.host)
        good = r.url.host == "beta.example"
        return httpx.Response(200, text=sse(said("ok"), USAGE, "[DONE]")) if good else httpx.Response(503)

    supplier(answer)
    assert customer.chat().json()["choices"][0]["message"]["content"] == "ok"
    assert asked == ["alpha.example", "beta.example"]
    assert len(db.rows("select * from ledger where kind='usage'")) == 1
    customer.chat()
    customer.chat()
    asked.clear()
    customer.chat()
    assert asked == ["beta.example"]  # three failures in a row: alpha rests for a minute


def test_no_second_supplier_once_text_was_sent_or_when_the_request_is_bad(customer, supplier):
    before = customer.available
    for reply, tries in (
        (httpx.Response(200, text=sse(said("half an ans"), {"error": {}})), 1),
        (httpx.Response(400), 1),
        (httpx.Response(500), 2),
    ):
        asked = []
        supplier(lambda r, asked=asked, reply=reply: asked.append(1) or reply)
        assert customer.chat().status_code == 502 and len(asked) == tries
    assert customer.available == before


def test_a_reply_without_usage_waits_for_a_person(customer, supplier):
    supplier(lambda r: httpx.Response(200, text=sse(said("ok"), "[DONE]")))
    rid = customer.chat().headers["x-request-id"]
    assert ledger.balance(customer.id)["held"] > 0
    ledger.finish(rid, "released")
    assert ledger.balance(customer.id)["held"] == 0


# ---------- payments ----------
def send(event, ts=None, signature=None):
    body, ts = json.dumps(event).encode(), ts or db.now()
    headers = {"x-timestamp": str(ts), "x-signature": signature or signing.webhook_signature(body, ts)}
    return TestClient(app).post("/webhooks/payments", content=body, headers=headers)


def test_a_payment_is_credited_once(customer):
    db.run("insert into payments values('pay_1',?,1000,'pending',?)", customer.id, db.now())
    before, paid = customer.available, {"id": "e1", "type": "paid", "payment_id": "pay_1", "cents": 1000}
    assert [send(paid).json()["result"], send(paid).json()["result"], send({**paid, "id": "e2"}).json()["result"]] == [
        "ok",
        "duplicate",
        "ok",
    ]
    assert customer.available == before + 10 * config.NANO
    send({**paid, "id": "e3", "type": "refunded"})
    send({**paid, "id": "e4", "type": "refunded"})
    assert customer.available == before


def test_a_forged_old_or_changed_payment_is_refused(customer):
    db.run("insert into payments values('pay_1',?,1000,'pending',?)", customer.id, db.now())
    before, paid = customer.available, {"id": "e1", "type": "paid", "payment_id": "pay_1", "cents": 1000}
    assert send(paid, signature="0" * 64).status_code == 400
    assert send(paid, ts=db.now() - 301).status_code == 400
    assert send({**paid, "cents": 1}).status_code == 400
    odd = TestClient(app).post(
        "/webhooks/payments",
        content=b"{}",
        headers={"x-timestamp": "²".encode("latin-1"), "x-signature": "é".encode("latin-1")},
    )
    assert odd.status_code == 400
    assert customer.available == before
    assert send(paid).json()["result"] == "ok"  # a refused event doesn't use up the real one


def test_a_paused_accounts_files_close(customer, outside):
    link = signing.file_link(customer.api.post("/v1/media", content=PNG).json()["id"]).removeprefix(config.BASE_URL)
    assert outside.get(link).status_code == 200
    db.run("update users set status='blocked'")
    assert outside.get(link).status_code == 404
