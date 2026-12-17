"""Log INFO da aplicação precisa chegar ao stdout do container.

Regressão: sem configuração, o logger raiz fica em WARNING e o
``logger.info`` de ``consulta_endereco_maps`` sumia em produção —
``docker logs`` vazio mesmo com a consulta rodando.
"""

import logging

from core.runtime.observabilidade import configurar_logging_aplicacao


def test_configurar_logging_emite_info_no_stdout(capsys):
    raiz = logging.getLogger()
    handlers_anteriores = list(raiz.handlers)
    nivel_anterior = raiz.level
    try:
        raiz.handlers = []
        raiz.setLevel(logging.WARNING)
        configurar_logging_aplicacao()
        configurar_logging_aplicacao()  # idempotente, sem duplicar
        logging.getLogger(
            "infra.assistente_atendimento.entrega_maps"
        ).info("consulta_endereco_maps %s", '{"codigo": "teste"}')
        saida = capsys.readouterr().out
        assert saida.count("consulta_endereco_maps") == 1
        assert "INFO" in saida
    finally:
        raiz.handlers = handlers_anteriores
        raiz.setLevel(nivel_anterior)
