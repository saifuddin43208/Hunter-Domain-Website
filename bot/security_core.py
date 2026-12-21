"""Persistent security helpers shared by the Hunter Domain bot API.

Rate-limit identities are keyed with a server-side HMAC so raw IP addresses and
usernames are not copied into the limiter table. Forwarded client-IP headers are
ignored unless the direct peer is explicitly listed in TRUSTED_PROXY_CIDRS.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import time


def init(db_factory) -> None:
    if len((os.getenv("API_SECRET", "") or "").strip()) < 32:
        raise RuntimeError("API_SECRET must contain at least 32 characters before security limits can be initialized.")
    with db_factory() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS hd_rate_limits (
            scope TEXT NOT NULL,
            identity_hash TEXT NOT NULL,
            window_started INTEGER NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            blocked_until INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY(scope, identity_hash)
        );
        CREATE INDEX IF NOT EXISTS idx_hd_rate_limits_updated
            ON hd_rate_limits(updated_at);
        """)


def _trusted_networks():
    networks = []
    for raw in os.getenv("TRUSTED_PROXY_CIDRS", "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            networks.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            # Invalid proxy configuration is ignored rather than trusted.
            continue
    return networks


def _is_trusted(address: str, networks) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in networks)


def client_ip(request) -> str:
    """Return the true client IP only behind an authenticated Vercel proxy.

    Vercel overwrites X-Forwarded-For with the visitor IP. We trust that value
    only when the request also carries the private proxy secret inserted by
    Vercel's deployment configuration. Direct callers cannot choose that value.
    For any other trusted proxy, TRUSTED_PROXY_CIDRS remains available.
    """
    peer = str(getattr(request, "remote", None) or "unknown").strip()
    secret = (os.getenv("VERCEL_PROXY_SECRET", "") or "").strip()
    supplied = request.headers.get("X-Hunter-Proxy-Secret", "")
    if secret and hmac.compare_digest(supplied, secret):
        forwarded = request.headers.get("X-Forwarded-For", "")
        for candidate in (part.strip() for part in forwarded.split(",")):
            if not candidate:
                continue
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                continue

    networks = _trusted_networks()
    if not networks or not _is_trusted(peer, networks):
        return peer[:64] or "unknown"

    forwarded = request.headers.get("X-Forwarded-For", "")
    chain = [part.strip() for part in forwarded.split(",") if part.strip()]
    for candidate in reversed(chain):
        if not _is_trusted(candidate, networks):
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                break
    return peer[:64] or "unknown"


def masked_ip(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
        if address.version == 4:
            network = ipaddress.ip_network(f"{address}/24", strict=False)
        else:
            network = ipaddress.ip_network(f"{address}/64", strict=False)
        return str(network)
    except ValueError:
        return "unknown"


def _identity_hash(scope: str, identity: str) -> str:
    secret_value = (os.getenv("API_SECRET", "") or "").strip()
    if len(secret_value) < 32:
        raise RuntimeError("API_SECRET must contain at least 32 characters.")
    secret = secret_value.encode("utf-8")
    message = f"{scope}\0{identity}".encode("utf-8", "replace")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def consume(db_factory, scope: str, identity: str, *, limit: int,
            window_seconds: int, block_seconds: int | None = None) -> tuple[bool, int]:
    """Consume one persistent rate-limit slot. Returns (allowed, retry_after)."""
    now = int(time.time())
    scope = str(scope)[:64]
    digest = _identity_hash(scope, str(identity)[:256])
    window = max(1, int(window_seconds))
    max_hits = max(1, int(limit))
    lock_for = max(1, int(block_seconds if block_seconds is not None else window))

    with db_factory() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT window_started,hits,blocked_until FROM hd_rate_limits WHERE scope=? AND identity_hash=?",
            (scope, digest),
        ).fetchone()
        if row and int(row["blocked_until"] or 0) > now:
            return False, int(row["blocked_until"]) - now

        if not row or now - int(row["window_started"]) >= window:
            window_started, hits, blocked_until = now, 0, 0
        else:
            window_started = int(row["window_started"])
            hits = int(row["hits"])
            blocked_until = 0

        hits += 1
        allowed = hits <= max_hits
        if not allowed:
            blocked_until = now + lock_for
        con.execute(
            "INSERT INTO hd_rate_limits(scope,identity_hash,window_started,hits,blocked_until,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(scope,identity_hash) DO UPDATE SET "
            "window_started=excluded.window_started,hits=excluded.hits,"
            "blocked_until=excluded.blocked_until,updated_at=excluded.updated_at",
            (scope, digest, window_started, hits, blocked_until, now),
        )
        # Opportunistic cleanup; never let the limiter table grow without bound.
        if now % 97 == 0:
            con.execute("DELETE FROM hd_rate_limits WHERE updated_at<?", (now - 7 * 86400,))
        return allowed, (lock_for if not allowed else 0)


def clear(db_factory, scope: str, identity: str) -> None:
    scope = str(scope)[:64]
    digest = _identity_hash(scope, str(identity)[:256])
    with db_factory() as con:
        con.execute("DELETE FROM hd_rate_limits WHERE scope=? AND identity_hash=?", (scope, digest))
