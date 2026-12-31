"""Links from customers can't be used to reach our own network."""

import asyncio

import httpx
import pytest

from gateway import safe_fetch


def fetch(url, most=1000):
    return asyncio.run(safe_fetch.fetch(url, most))


@pytest.fixture
def dns(monkeypatch):
    """Say where names lead, and record what we really connect to."""
    asked = []

    def set_up(addresses, answer=None):
        async def resolve(host):
            return addresses

        def reply(r):
            asked.append(r)
            return answer or httpx.Response(200, content=b"a photo")

        monkeypatch.setattr(safe_fetch, "resolve", resolve)
        monkeypatch.setattr(safe_fetch, "client", httpx.AsyncClient(transport=httpx.MockTransport(reply)))
        return asked

    return set_up


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "0.0.0.0", "100.64.0.1", "224.0.0.1",
     "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1"],
)  # fmt: skip
def test_private_addresses_are_refused(dns, address):
    asked = dns([address])
    with pytest.raises(ValueError, match="public website"):
        fetch("https://photos.example/a.png")
    assert not asked


def test_one_private_address_among_public_ones_is_enough_to_refuse(dns):
    asked = dns(["93.184.215.14", "127.0.0.1"])
    with pytest.raises(ValueError, match="public website"):
        fetch("https://photos.example/a.png")
    assert not asked


def test_we_connect_to_the_address_we_checked(dns):
    """So the name can't lead somewhere else a moment later (DNS rebinding)."""
    asked = dns(["93.184.215.14"])
    assert fetch("https://photos.example/a.png?x=1") == b"a photo"
    assert str(asked[0].url) == "https://93.184.215.14/a.png?x=1"
    assert asked[0].headers["host"] == "photos.example" and asked[0].extensions["sni_hostname"] == "photos.example"


@pytest.mark.parametrize(
    "url", ["http://photos.example/a", "https://photos.example:8443/a", "https://user@photos.example/a",
     "file:///etc/passwd", "https://", "https://[bad"]
)  # fmt: skip
def test_only_ordinary_https_links(dns, url):
    asked = dns(["93.184.215.14"])
    with pytest.raises(ValueError):
        fetch(url)
    assert not asked


def test_a_redirect_is_not_followed(dns):
    asked = dns(["93.184.215.14"], httpx.Response(302, headers={"location": "https://127.0.0.1/"}))
    with pytest.raises(ValueError, match="answered 302"):
        fetch("https://photos.example/a")
    assert len(asked) == 1


def test_a_big_file_is_cut_short(dns):
    dns(["93.184.215.14"], httpx.Response(200, content=b"0" * 2_000_001))
    with pytest.raises(ValueError, match="over 2 MB"):
        fetch("https://photos.example/a", 2_000_000)
