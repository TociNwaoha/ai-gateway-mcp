"""Who can reach what. These tests walk every address the app has, so a new one can't be forgotten."""

import re

import pytest
from conftest import PNG, SURE, Customer
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from gateway import config, db, limits, signing
from gateway.app import NoQuery, app

OPEN = {"/healthz"}  # what anyone may read, with nothing of anyone's in it


def every_address():
    def walk(routes):
        for r in routes:
            if isinstance(r, APIRoute):
                yield from ((m, r.path) for m in r.methods - {"HEAD", "OPTIONS"})
            elif hasattr(r, "original_router"):
                yield from walk(r.original_router.routes)

    return sorted(set(walk(app.routes)))


def test_the_walk_finds_the_addresses():
    found = every_address()
    assert ("POST", "/v1/mcp") in found and ("DELETE", "/api/keys/{key_id}") in found and len(found) >= 15


@pytest.mark.parametrize(("method", "path"), every_address())
def test_nothing_private_opens_without_signing_in(outside, method, path):
    if path in OPEN:
        return
    r = outside.request(method, re.sub(r"\{\w+\}", "1", path), json=None if method == "GET" else {})
    assert r.status_code in (400, 401, 403, 404, 405), (method, path, r.status_code)
    if path.startswith("/v1/") and method != "GET":
        assert r.status_code == 401


@pytest.mark.parametrize(("method", "path"), [a for a in every_address() if a[0] != "GET" and a[1].startswith("/api/")])
def test_another_website_cannot_act_for_a_signed_in_user(customer, method, path):
    """The browser sends the cookie along, but another site can't add our header."""
    victim = TestClient(app, cookies=customer.web.cookies)
    good = {"email": "x@example.com", "password": "long-enough-pw", "name": "k"}
    r = victim.request(method, re.sub(r"\{\w+\}", "1", path), json=good)
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"


def test_one_customer_never_reaches_anothers_things(customer, other):
    other.fund(5)
    photo = customer.photo()
    said, _ = customer.tool("make_image", prompt="a secret barn")
    image = re.search(r"img_\w+", said)[0]
    started, _ = customer.tool("make_avatar", image=photo, text="hello", approved_usd=1, **SURE)
    job = re.search(r"job_\w+", started)[0]
    for mine in (photo, image):
        assert customer.web.get("/v1/media/" + mine).status_code == 200
        assert other.web.get("/v1/media/" + mine).status_code == 404
        assert other.tool("make_avatar", image=mine, text="hi", approved_usd=1, **SURE) == (
            "That image isn't on this account.",
            True,
        )
    assert other.tool("check_job", id=job) == ("There is no such job on this account.", True)
    assert other.tool("list_my_files") == ("Nothing here yet.", False)
    assert customer.raw[:9] not in str(other.web.get("/api/keys").json())


# ---------- signed links ----------
def path(link):
    return link.removeprefix(config.BASE_URL)


def upload_path(c):
    return path(re.search(r'"(http\S+/upload\S+)"', c.tool("get_upload_link")[0])[1])


def test_a_file_link_opens_one_file_for_a_while(customer, outside, monkeypatch):
    a, b = (path(signing.file_link(customer.photo())) for _ in "ab")
    assert outside.get(a).status_code == 200
    bare, query = a.split("?")
    later = re.sub(r"e=(\d+)", lambda m: f"e={int(m[1]) + 9}", a)
    for bad in (bare, bare + "?" + b.split("?")[1], later, bare + "?e=9999999999&s=é"):
        assert outside.get(bad).status_code == 404, bad
    monkeypatch.setattr(signing, "now", lambda: db.now() + signing.FILE_SECONDS + 1)
    assert outside.get(a).status_code == 404


def test_an_upload_link_only_adds(customer, outside):
    link = upload_path(customer)
    assert customer.raw not in link
    added = outside.post(link, content=PNG)
    assert added.status_code == 200 and added.json()["id"] in customer.tool("list_my_files")[0]
    token = link.split("k=")[1]
    *_, expires, signature = token.split(".")
    assert outside.get(f"/v1/media/{added.json()['id']}?e={expires}&s={signature}").status_code == 404
    assert outside.post("/v1/mcp", headers={"Authorization": "Bearer " + token}, json={}).status_code == 401


def test_a_changed_upload_link_is_dead(customer, other, outside, monkeypatch):
    user, key, expires, signature = upload_path(customer).split("k=")[1].split(".")
    for bad in (
        f"{int(user) + 1}.{key}.{expires}.{signature}",
        f"{user}.{int(key) + 1}.{expires}.{signature}",
        f"{user}.{key}.{int(expires) + 9}.{signature}",
        f"{user}.{key}.{expires}.{'0' * 64}",
        f"{user}.{key}.{expires}.é",
        f"{user}.{key}.{expires}",
        "",
        "².1.9999999999.x",
        "1.1." + "9" * 40 + ".x",
    ):
        assert outside.post("/upload", params={"k": bad}, content=PNG).status_code == 404, bad
    monkeypatch.setattr(signing, "now", lambda: int(expires) + 1)
    assert outside.post(f"/upload?k={user}.{key}.{expires}.{signature}", content=PNG).status_code == 404
    assert not db.rows("select * from media")


def test_an_upload_link_dies_with_its_key(customer, outside):
    link = upload_path(customer)
    [key] = customer.web.get("/api/keys").json()
    customer.web.delete(f"/api/keys/{key['id']}")
    assert outside.post(link, content=PNG).status_code == 404


@pytest.mark.parametrize("body", [b"", b"hello", b"<html><script>alert(1)</script>", b"%PDF-1.4", b"MZ\x90\0"])
def test_only_photos_are_kept(customer, body):
    assert customer.api.post("/v1/media", content=body).status_code == 400
    assert not db.rows("select * from media")


# ---------- the edges ----------
def test_a_large_body_is_refused_even_when_sent_in_pieces(customer, outside):
    pieces = (b"0" * 500_000 for _ in range(9))
    assert outside.post(upload_path(customer), content=pieces).status_code == 413
    assert customer.api.post("/v1/media", content=b"0" * 4_000_001).status_code == 413
    assert not db.rows("select * from media")


def test_every_answer_has_the_security_headers(outside):
    for r in (outside.get("/healthz"), outside.get("/missing"), outside.post("/v1/mcp")):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in r.headers["content-security-policy"] and r.headers["cache-control"] == "no-store"


def test_the_access_log_leaves_out_signatures():
    import logging

    args = ("1.2.3.4:5", "GET", "/v1/media/img_1?e=1&s=SIGNATURE", "1.1", 200)
    r = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d', args, None)
    assert NoQuery().filter(r) and r.getMessage() == '1.2.3.4:5 - "GET /v1/media/img_1 HTTP/1.1" 200'


def test_an_ipv6_home_counts_as_one_caller():
    def who(host):
        return limits.caller(type("R", (), {"client": type("C", (), {"host": host})}))

    assert who("1.2.3.4") == "1.2.3.4"
    assert who("2001:db8:1:2::9") == who("2001:db8:1:2:ffff::1") != who("2001:db8:1:3::9")


def test_a_second_account_with_the_same_email_is_refused(customer):
    with pytest.raises(AssertionError, match="exists"):
        Customer("A@example.com")
