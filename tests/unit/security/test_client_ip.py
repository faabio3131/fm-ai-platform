"""IP do cliente para a prova de aceite: proxy só é confiado quando conhecido."""

from __future__ import annotations

from starlette.requests import Request

from http_api.client_ip import client_ip


def _request(peer: str, headers: dict[str, str] | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request(
        {"type": "http", "client": (peer, 1234), "headers": raw, "method": "GET"}
    )


TRUSTED = frozenset({"127.0.0.1", "::1"})


def test_sem_proxy_usa_o_ip_da_conexao() -> None:
    assert client_ip(_request("198.51.100.4"), trusted=TRUSTED) == "198.51.100.4"


def test_cabecalho_de_cliente_nao_confiavel_e_ignorado() -> None:
    request = _request("198.51.100.4", {"X-Forwarded-For": "10.9.9.9"})
    assert client_ip(request, trusted=TRUSTED) == "198.51.100.4"


def test_proxy_confiavel_entrega_o_primeiro_salto_externo() -> None:
    request = _request(
        "127.0.0.1", {"X-Forwarded-For": "1.1.1.1, 203.0.113.9, 127.0.0.1"}
    )
    assert client_ip(request, trusted=TRUSTED) == "203.0.113.9"


def test_proxy_confiavel_com_x_real_ip() -> None:
    request = _request("127.0.0.1", {"X-Real-IP": "203.0.113.10"})
    assert client_ip(request, trusted=TRUSTED) == "203.0.113.10"


def test_valor_invalido_no_cabecalho_cai_para_a_conexao() -> None:
    request = _request("127.0.0.1", {"X-Forwarded-For": "nao-e-ip"})
    assert client_ip(request, trusted=TRUSTED) == "127.0.0.1"
