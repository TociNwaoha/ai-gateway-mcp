"""The MCP server as an agent sees it: what it reads, what it may spend, and whose yes counts."""

import re

import pytest
from conftest import PNG, SURE, Customer

from gateway import config, db, mcp, media

LONG = "word " * 56  # 280 characters, about 20 seconds, so $2.00


def started():
    return db.rows("select * from requests")


@pytest.fixture
def rich(customer):
    customer.fund(50)
    return customer


def test_an_agent_can_connect_and_list_the_tools(customer):
    hello = customer.rpc("initialize", protocolVersion="2025-06-18").json()["result"]
    assert hello["protocolVersion"] == "2025-06-18" and hello["serverInfo"]["name"] == config.SITE
    assert (
        customer.rpc("initialize", protocolVersion="1999-01-01").json()["result"]["protocolVersion"] == mcp.VERSIONS[0]
    )
    tools = customer.rpc("tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == set(mcp.TOOLS) and all(t["inputSchema"]["type"] == "object" for t in tools)
    # Claude Code cuts instructions and descriptions at 2,048 characters without saying so.
    assert len(hello["instructions"]) <= 2000 and all(len(t["description"]) <= 2000 for t in tools)


def test_the_guides_only_name_tools_that_exist(customer):
    fields = {f for t in mcp.described() for f in t["inputSchema"].get("properties", {})}
    for topic in mcp.GUIDES:
        guide, bad = customer.tool("how_to", topic=topic)
        assert not bad and set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", guide)) <= set(mcp.TOOLS) | fields


def test_a_small_job_just_runs(customer):
    said, bad = customer.tool("make_image", prompt="a barn")
    assert not bad and "Cost $0.02" in said and customer.available == config.SIGNUP_CREDIT - config.NANO // 50


def test_a_dear_job_waits_for_a_yes(rich):
    job, before = {"prompt": "a barn", "model": "demo-image-pro", "n": 4}, rich.available
    said, bad = rich.tool("make_image", **job)
    assert not bad and "Not started, and nothing was charged" in said and "costs $0.60" in said
    said, _ = rich.tool("make_image", **job, approved_usd=0.10)
    assert "over the $0.10 approved" in said
    assert not started() and rich.available == before
    said, bad = rich.tool("make_image", **job, approved_usd=0.60)
    assert not bad and "Cost $0.60" in said and rich.available == before - 6 * config.NANO // 10


def test_a_budget_counts_for_small_jobs_too(rich):
    assert "Not started" in rich.tool("make_image", prompt="x", model="demo-image-pro", approved_usd=0.01)[0]
    assert not started()


@pytest.mark.parametrize("approved", [-1, "NaN", "Infinity", "all of it"])
def test_an_odd_approval_is_refused(rich, approved):
    assert rich.tool("make_image", prompt="x", approved_usd=approved)[1] and not started()


def test_an_avatar_needs_the_price_and_the_permission(rich):
    job = {"image": rich.photo(), "text": LONG}
    for given in ({}, {"approved_usd": 5}, {"user_confirmed": False, "approved_usd": 5}):
        said, bad = rich.tool("make_avatar", **job, **given)
        assert not bad and media.CONFIRM in said and "costs $2.00" in said and "Not started" in said
    said, _ = rich.tool("make_avatar", **job, **SURE)  # permission alone isn't a yes to the price
    assert "costs $2.00" in said and media.CONFIRM not in said
    assert rich.tool("make_avatar", **job, user_confirmed="true", approved_usd=5)[1]  # only a real true counts
    assert not started()


def test_a_talking_avatar_from_start_to_finish(rich, outside, monkeypatch):
    before = rich.available
    said, bad = rich.tool("make_avatar", image=rich.photo(), text=LONG, approved_usd=2, **SURE)
    assert not bad and "Started" in said
    job = re.search(r"job_\w+", said)[0]
    assert db.one("select sentence from confirmations where job_id=?", job)["sentence"] == media.CONFIRM
    assert "Still running" in rich.tool("check_job", id=job)[0] and rich.available == before - 2 * config.NANO
    monkeypatch.setattr(media, "now", lambda: db.now() + media.JOB_SECONDS + 1)
    said, _ = rich.tool("check_job", id=job)
    assert "Completed" in said and "Cost $2.00" in said
    rich.tool("check_job", id=job)
    assert rich.available == before - 2 * config.NANO  # looking twice doesn't charge twice
    monkeypatch.undo()


def test_a_keys_daily_limit_holds_whatever_the_agent_claims():
    """The server can't tell a made-up yes from a real one. This is what stops an agent that lies."""
    c = Customer("limit@example.com", daily_limit_usd=1)
    c.fund(50)
    said, bad = c.tool("make_avatar", image=c.photo(), text=LONG, approved_usd=1000, **SURE)
    assert bad and "daily spending limit" in said and not started()


@pytest.mark.parametrize(
    "wrong", [{"text": ""}, {"image": "img_nothing"}, {"model": "x"}, {"model": "demo-image"}, {"extra": 1}]
)
def test_mistakes_are_explained_and_free(rich, wrong):
    said, bad = rich.tool("make_avatar", **{"image": rich.photo(), "text": "hi", "approved_usd": 5, **SURE, **wrong})
    assert bad and len(said) > 10 and not started()


def test_a_web_page_cannot_use_the_server(customer):
    call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert customer.api.post("/v1/mcp", json=call, headers={"Origin": "https://evil.example"}).status_code == 403
    assert customer.api.post("/v1/mcp", json=call, headers={"Origin": config.BASE_URL}).status_code == 200


def test_the_protocols_edges(customer):
    post = customer.api.post
    assert post("/v1/mcp", content=b"{").json()["error"]["code"] == -32700
    assert post("/v1/mcp", json=[]).json()["error"]["code"] == -32600
    assert post("/v1/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert customer.rpc("resources/list").json()["error"]["code"] == -32601
    assert customer.rpc("tools/call", name="rm").json()["error"]["code"] == -32602
    assert customer.rpc("tools/call", name=["x"]).json()["error"]["code"] == -32602
    assert customer.api.get("/v1/mcp").status_code == 405


def test_an_uploaded_photo_becomes_an_avatar(rich, outside):
    """The path a person takes: upload with a link, then ask for a video."""
    link = re.search(r'"(http\S+/upload\S+)"', rich.tool("get_upload_link")[0])[1].removeprefix(config.BASE_URL)
    photo = outside.post(link, content=PNG).json()["id"]
    assert "Started" in rich.tool("make_avatar", image=photo, text="hello", approved_usd=1, **SURE)[0]
