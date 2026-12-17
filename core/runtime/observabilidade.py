"""Configuração de logging da aplicação.

Sem esta configuração o logger raiz fica em WARNING (padrão do
Python) e nenhum ``logger.info`` da aplicação chega ao stdout do
container — foi o que escondeu o log ``consulta_endereco_maps`` em
produção: a consulta rodava, mas ``docker logs`` não mostrava nada.
O uvicorn configura apenas os loggers dele, não o da aplicação.
"""

from __future__ import annotations

import logging
import os
import sys

_NOME_HANDLER = "fm_ai_stdout"


def configurar_logging_aplicacao() -> None:
    """Garante handler no stdout e nível INFO (ou ``FM_AI_LOG_LEVEL``).

    Idempotente: chamadas repetidas (factory da API, testes) não
    duplicam handler nem derrubam configuração já existente.
    """
    nivel_nome = os.getenv("FM_AI_LOG_LEVEL", "INFO").strip().upper()
    nivel = getattr(logging, nivel_nome, None)
    if not isinstance(nivel, int):
        nivel = logging.INFO
    raiz = logging.getLogger()
    if not any(
        getattr(handler, "name", None) == _NOME_HANDLER
        for handler in raiz.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler.name = _NOME_HANDLER
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s %(message)s"
            )
        )
        raiz.addHandler(handler)
    if raiz.level == logging.NOTSET or raiz.level > nivel:
        raiz.setLevel(nivel)
