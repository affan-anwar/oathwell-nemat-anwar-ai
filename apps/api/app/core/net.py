"""Client address detection behind a reverse proxy.

A forwarded header (X-Forwarded-For) is only a claim made by whoever sent the request. It is believed ONLY when the request
arrived directly from a proxy the operator named in TRUSTED_PROXIES. The header is then read from the right: each hop that is
itself a trusted proxy is skipped, and the first address that is not a trusted proxy is the client. Anything an attacker adds
to the left of that address is never used."""
import ipaddress

MAX_HEADER_CHARS = 1000
MAX_HOPS = 20


def parse_trusted_proxies(raw: str | None) -> tuple:
    """'10.0.0.5, 172.28.0.0/24, ::1' -> networks. Anything vague or broad is refused so a typo can never trust the whole internet."""
    nets = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part in ("*", "all", "any"):
            raise ValueError("TRUSTED_PROXIES must list specific proxy addresses. A wildcard would let anyone forge their address")
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError(f"TRUSTED_PROXIES contains an invalid address or network: {part!r}")
        if net.prefixlen == 0:
            raise ValueError("TRUSTED_PROXIES cannot trust every address (a /0 network)")
        nets.append(net)
    return tuple(nets)


def _ip(text: str):
    try:
        ip = ipaddress.ip_address(text.strip().split("%")[0])  # drop an IPv6 zone id
    except ValueError:
        return None
    return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip


def _trusted(ip, nets) -> bool:
    return any(ip.version == n.version and ip in n for n in nets)


def client_ip(request, trusted=None) -> str:
    """The address to rate-limit and audit. Never raises. Returns 'unknown' when the server has no peer address at all."""
    if trusted is None:
        from app.core.config import get_settings  # imported here: config imports this module
        trusted = get_settings().trusted_proxies
    c = request.client
    if not c or not c.host:
        return "unknown"  # no peer, so there is nothing to base trust on: forwarded headers are ignored
    peer = _ip(c.host)
    if peer is None:
        return c.host[:64]  # not an IP (for example a unix socket name): cannot be a trusted proxy
    if not trusted or not _trusted(peer, trusted):
        return str(peer)  # a direct client, or an untrusted sender: whatever it wrote in a forwarded header is ignored
    chain = ",".join(request.headers.getlist("x-forwarded-for"))
    tokens = [t.strip() for t in chain.split(",") if t.strip()]
    if not tokens or len(chain) > MAX_HEADER_CHARS or len(tokens) > MAX_HOPS:
        return str(peer)
    for tok in reversed(tokens):  # right to left: the hops closest to us were added by our own proxies
        ip = _ip(tok)
        if ip is None:
            return str(peer)  # garbage in the chain: do not guess
        if not _trusted(ip, trusted):
            return str(ip)
    return str(peer)  # every hop was a trusted proxy
