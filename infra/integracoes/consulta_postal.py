"""Consulta postal complementar por CEP.

Envia somente o CEP (sem número, nome ou qualquer dado do cliente).
O logradouro retornado é apenas ajuda para formular uma nova consulta
ao Google Maps; nunca é prova do imóvel nem do número.
"""

from __future__ import annotations

import re

import requests


def logradouro_por_cep(cep: str) -> dict[str, str] | None:
    digitos = re.sub(r"\D", "", cep)
    if not re.fullmatch(r"\d{8}", digitos):
        return None
    try:
        resposta = requests.get(
            f"https://viacep.com.br/ws/{digitos}/json/",
            timeout=3,
            allow_redirects=False,
        )
        resposta.raise_for_status()
        payload = resposta.json()
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("erro"):
        return None
    if str(payload.get("cep", "")).replace("-", "") != digitos:
        return None
    campos = ("logradouro", "bairro", "localidade", "uf")
    dados = {campo: str(payload.get(campo) or "").strip()[:140] for campo in campos}
    if not dados["logradouro"] or not dados["localidade"] or not dados["uf"]:
        return None
    return dados
