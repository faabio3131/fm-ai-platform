"""IP de quem fez a requisição, considerando apenas proxies confiáveis.

O cabeçalho X-Forwarded-For só é lido quando a conexão chega de um proxy
listado em FM_TRUSTED_PROXY_IPS (por padrão, o próprio servidor: 127.0.0.1 e
::1, que é onde fica o proxy reverso). Assim um cliente não consegue informar
um IP falso mandando o cabeçalho direto.
"""

from __future__ import annotations

import ipaddress
import os

from fastapi import Request

_DEFAULT_TRUSTED = ("127.0.0.1", "::1")


def _ip(value: str) -> str | None:
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def trusted_proxies() -> frozenset[str]:
    raw = os.getenv("FM_TRUSTED_PROXY_IPS", "")
    values = [item for item in raw.split(",") if item.strip()] or list(_DEFAULT_TRUSTED)
    return frozenset(ip for ip in (_ip(item) for item in values) if ip)


def client_ip(request: Request, *, trusted: frozenset[str] | None = None) -> str | None:
    proxies = trusted if trusted is not None else trusted_proxies()
    peer = _ip(request.client.host) if request.client else None
    if peer is None or peer not in proxies:
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [hop for hop in (_ip(item) for item in forwarded.split(",")) if hop]
    # Do mais próximo para o mais distante: o primeiro que não é proxy
    # confiável é o cliente.
    for hop in reversed(hops):
        if hop not in proxies:
            return hop
    real_ip = _ip(request.headers.get("x-real-ip", ""))
    return real_ip or peer
