"""Client address detection behind a reverse proxy, and the login rate limits that depend on it."""
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.net import client_ip, parse_trusted_proxies
from app.db.models import LoginAttempt
from app.main import app

PROXY = parse_trusted_proxies("10.0.0.5")


def req(peer, xff=None):
    """A real Starlette request. `xff` may be one header value or a list (a client may send several header lines)."""
    vals = [xff] if isinstance(xff, str) else (xff or [])
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [(b"x-forwarded-for", v.encode()) for v in vals], "client": (peer, 4000) if peer is not None else None})


# ----------------------------------------------------------------- the helper itself
def test_a_direct_client_is_identified_by_its_own_address_and_forwarded_headers_are_ignored():
    assert client_ip(req("203.0.113.7"), ()) == "203.0.113.7"
    assert client_ip(req("203.0.113.7", "1.2.3.4"), ()) == "203.0.113.7"  # nobody is trusted, so the claim is ignored
    assert client_ip(req("2001:db8::7", "1.2.3.4"), ()) == "2001:db8::7"


def test_a_trusted_proxy_may_tell_us_the_real_client():
    assert client_ip(req("10.0.0.5", "203.0.113.9"), PROXY) == "203.0.113.9"
    assert client_ip(req("10.0.0.5", "2001:db8::9"), PROXY) == "2001:db8::9"
    assert client_ip(req("10.0.0.5", "::ffff:203.0.113.9"), PROXY) == "203.0.113.9"  # an IPv4 address in IPv6 clothing is the same client
    assert client_ip(req("10.0.0.5"), PROXY) == "10.0.0.5"  # a trusted proxy that sent no header: we only know the proxy


def test_forwarded_headers_from_anyone_who_is_not_a_trusted_proxy_are_ignored():
    assert client_ip(req("198.51.100.20", "203.0.113.9"), PROXY) == "198.51.100.20"  # a client pretending to be behind a proxy
    assert client_ip(req("10.0.0.6", "203.0.113.9"), PROXY) == "10.0.0.6"  # next to the proxy, but not the proxy
    assert client_ip(req("10.0.0.5", "203.0.113.9"), parse_trusted_proxies("10.0.0.0/24")) == "203.0.113.9"  # a network can be trusted as a whole
    assert client_ip(req("10.0.1.5", "203.0.113.9"), parse_trusted_proxies("10.0.0.0/24")) == "10.0.1.5"  # and its neighbour network is not


def test_a_missing_client_address_gives_unknown_and_never_trusts_a_forwarded_header():
    assert client_ip(req(None), PROXY) == "unknown"
    assert client_ip(req(None, "203.0.113.9"), PROXY) == "unknown"
    assert client_ip(req(None, "203.0.113.9"), ()) == "unknown"
    r = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "client": ("", 0)})
    assert client_ip(r, PROXY) == "unknown"  # an empty host is no address either


def test_with_several_forwarded_addresses_only_the_part_our_own_proxies_wrote_is_believed():
    # the attacker sent "6.6.6.6"; our proxy appended the real client; the trusted proxy is the peer
    assert client_ip(req("10.0.0.5", "6.6.6.6, 203.0.113.9"), PROXY) == "203.0.113.9"
    assert client_ip(req("10.0.0.5", "6.6.6.6, 5.5.5.5, 203.0.113.9"), PROXY) == "203.0.113.9"
    two = parse_trusted_proxies("10.0.0.5, 10.0.0.7")  # a CDN in front of our proxy: both hops are skipped
    assert client_ip(req("10.0.0.5", "6.6.6.6, 203.0.113.9, 10.0.0.7"), two) == "203.0.113.9"
    assert client_ip(req("10.0.0.5", ["6.6.6.6", "203.0.113.9, 10.0.0.7"]), two) == "203.0.113.9"  # the same chain split over two header lines
    assert client_ip(req("10.0.0.5", "203.0.113.9, 10.0.0.7"), PROXY) == "10.0.0.7"  # a hop we were not told to trust is the client
    assert client_ip(req("10.0.0.5", "10.0.0.7, 10.0.0.5"), two) == "10.0.0.5"  # every hop is a trusted proxy


@pytest.mark.parametrize("bad", ["not-an-ip", "203.0.113.9, garbage", "203.0.113.999", "203.0.113.9; DROP TABLE", ",,,", "x" * 1200, ", ".join(["1.1.1.1"] * 25)])
def test_a_malformed_or_oversized_forwarded_header_is_never_guessed_at(bad):
    assert client_ip(req("10.0.0.5", bad), PROXY) == "10.0.0.5"  # fall back to the proxy's own address: shared bucket, but not spoofable


def test_the_trusted_proxy_setting_refuses_anything_broad_or_malformed():
    assert [str(n) for n in parse_trusted_proxies(" 10.0.0.5, 172.28.0.0/24 ,::1 ")] == ["10.0.0.5/32", "172.28.0.0/24", "::1/128"]
    assert parse_trusted_proxies("") == () and parse_trusted_proxies(None) == () and parse_trusted_proxies(" , ") == ()
    for bad in ("*", "all", "0.0.0.0/0", "::/0", "10.0.0.5, *", "not-an-ip", "10.0.0.5/99", "10.0.0.5;11.0.0.1"):
        with pytest.raises(ValueError):
            parse_trusted_proxies(bad)


# ----------------------------------------------------------------- the real login route and its limits
def fail(c, email, xff=None):
    return c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-1"}, headers={"x-forwarded-for": xff} if xff else {})


def proxied(client, peer="10.0.0.5"):
    return TestClient(app, client=(peer, 4000))  # a second connection to the same app and database, arriving from `peer`


def test_the_ip_limit_still_blocks_a_direct_client_and_rotating_forged_headers_do_not_help(client, monkeypatch):
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "1")  # the per-address limit is 6 failures
    for i in range(6):
        assert fail(client, f"a{i}@example.com", f"203.0.113.{i}").status_code == 401  # a different forged address each time
    r = fail(client, "a7@example.com", "203.0.113.200")
    assert r.status_code == 429 and "Too many failed sign-in attempts" in r.json()["detail"]


def test_behind_a_trusted_proxy_each_real_client_has_its_own_limit(client, monkeypatch, db_session):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.5")
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "1")
    p = proxied(client)
    for i in range(6):
        assert fail(p, f"b{i}@example.com", "203.0.113.1").status_code == 401
    assert fail(p, "b7@example.com", "203.0.113.1").status_code == 429  # this client is blocked
    assert fail(p, "b8@example.com", "203.0.113.2").status_code == 401  # but other people behind the same proxy are not
    ips = {a.ip for a in db_session.query(LoginAttempt).all()}
    assert ips == {"203.0.113.1", "203.0.113.2"}  # the real addresses were stored, not the proxy's


def test_a_forged_header_cannot_reset_the_limit_behind_a_trusted_proxy(client, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.5")
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "1")
    p = proxied(client)
    for i in range(6):  # the attacker prepends a new fake address each time; our proxy appends the real one
        assert fail(p, f"c{i}@example.com", f"1.1.1.{i}, 203.0.113.50").status_code == 401
    assert fail(p, "c9@example.com", "9.9.9.9, 203.0.113.50").status_code == 429


def test_an_untrusted_sender_cannot_borrow_a_trusted_proxys_privileges(client, monkeypatch, db_session):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.5")
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "1")
    stranger = proxied(client, "198.51.100.20")  # not the proxy
    for i in range(6):
        assert fail(stranger, f"d{i}@example.com", f"203.0.113.{i}").status_code == 401
    assert fail(stranger, "d9@example.com", "203.0.113.77").status_code == 429
    assert {a.ip for a in db_session.query(LoginAttempt).all()} == {"198.51.100.20"}


def test_the_per_email_limit_is_preserved_whatever_address_the_attacker_uses(client, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.5")
    monkeypatch.setenv("LOGIN_MAX_FAILURES", "2")
    p = proxied(client)
    assert fail(p, "victim@example.com", "203.0.113.1").status_code == 401
    assert fail(p, "victim@example.com", "203.0.113.2").status_code == 401
    r = fail(p, "victim@example.com", "203.0.113.3")  # a third, brand-new address, same account
    assert r.status_code == 429 and "Too many failed sign-in attempts" in r.json()["detail"]


def test_a_correct_password_still_signs_in_behind_a_trusted_proxy(client, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.5")
    client.post("/api/v1/auth/register", json={"email": "ok@example.com", "password": "correct-horse-9", "full_name": "Ok User"})
    r = proxied(client).post("/api/v1/auth/login", json={"email": "ok@example.com", "password": "correct-horse-9"}, headers={"x-forwarded-for": "203.0.113.8"})
    assert r.status_code == 200 and r.json()["access_token"]


def test_a_broken_proxy_setting_stops_the_app_instead_of_trusting_everyone(monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setenv("TRUSTED_PROXIES", "*")
    with pytest.raises(ValueError, match="wildcard"):
        get_settings()
