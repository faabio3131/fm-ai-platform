"""Diagnóstico HTTP do Gerente IA não pode vazar conteúdo sensível."""
from __future__ import annotations

import json
import logging

from http_api.gerente_ia_web import _tratar_erro


def test_gerente_ia_503_registra_apenas_metadados_sanitizados(caplog):
    segredo = "TOKEN_SENSIVEL_NUNCA_LOGAR"
    with caplog.at_level(logging.ERROR, logger="http_api.gerente_ia_web"):
        try:
            raise RuntimeError(segredo)
        except RuntimeError as exc:
            resposta = _tratar_erro(exc)
    assert resposta.status_code == 503
    assert json.loads(resposta.body) == {"erro": "gerente_ia.indisponivel"}
    assert "RuntimeError" in caplog.text
    assert "gerente_ia.failure" in caplog.text
    assert segredo not in caplog.text
