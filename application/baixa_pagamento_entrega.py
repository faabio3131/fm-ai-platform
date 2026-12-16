"""Baixa manual do pagamento na entrega/retirada (D4).

Dinheiro: confirmação manual do caixa/entregador. Maquininha
crédito/débito: reaproveita a conciliação de cartão presencial do PDV
(referência auditável NSU/autorização). Cobrança online nunca é baixada
manualmente aqui — só o provedor confirma.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from application.cobranca_online import detalhes_pagamento_pedido
from application.finalizacao_pagamento import (
    finalizar_pagamento_liquidado_em_transacao,
)
from core.pagamentos.modelos import MetodoPagamento
from core.pagamentos.servicos import confirmar_pagamento
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.transacoes.uow import UnitOfWorkV1

SessionFactory = Callable[[], Session]


class BaixaPagamentoInvalida(ValueError):
    """Baixa manual não permitida para esta obrigação."""


@dataclass(frozen=True)
class ResultadoBaixaPagamento:
    pedido_id: str
    pagamento_id: str
    pagamento_status: str
    metodo: str
    forma_rotulo: str | None
    idempotente: bool


def baixar_pagamento_na_entrega(
    *,
    contexto: ContextoExecucao,
    pedido_id: str,
    session_factory: SessionFactory,
    referencia_terminal: str | None = None,
    autorizado_no_terminal: bool = False,
) -> ResultadoBaixaPagamento:
    if Permissao.PAGAMENTO_CONFIRMAR not in contexto.permissoes:
        raise PermissionError("seguranca.pagamento_confirmar_permissao_exigida")
    with session_factory() as session:
        detalhes = detalhes_pagamento_pedido(
            session=session,
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            pedido_id=pedido_id,
        )
    if detalhes is None:
        raise LookupError("pagamento_nao_encontrado")
    if detalhes.get("momento") == "agora" or (
        detalhes.get("provedor") and not detalhes.get("recebimento_posterior")
    ):
        raise BaixaPagamentoInvalida(
            "cobranca_online_nao_aceita_baixa_manual"
        )
    if detalhes.get("divergencia_valor"):
        raise BaixaPagamentoInvalida("divergencia_exige_conferencia_humana")
    pagamento_id = str(detalhes["pagamento_id"])
    metodo = MetodoPagamento(str(detalhes["metodo"]))

    if metodo in {MetodoPagamento.CARTAO_CREDITO, MetodoPagamento.CARTAO_DEBITO}:
        # A conciliação do PDV exige PDV_OPERAR; caixa da Central baixa
        # com PAGAMENTO_CONFIRMAR (contexto estreito equivalente).
        from dataclasses import replace

        from application.pdv_cartao_terminal import (
            confirmar_cartao_terminal_pdv,
        )

        contexto_terminal = replace(
            contexto,
            permissoes=frozenset(
                set(contexto.permissoes) | {Permissao.PDV_OPERAR}
            ),
        )
        resultado = confirmar_cartao_terminal_pdv(
            contexto=contexto_terminal,
            pagamento_id=pagamento_id,
            referencia_terminal=referencia_terminal or "",
            autorizado_no_terminal=autorizado_no_terminal,
            session_factory=session_factory,
        )
        return ResultadoBaixaPagamento(
            pedido_id=pedido_id,
            pagamento_id=pagamento_id,
            pagamento_status=resultado.status,
            metodo=resultado.metodo,
            forma_rotulo=detalhes.get("forma_rotulo"),
            idempotente=resultado.idempotente,
        )

    if metodo not in {
        MetodoPagamento.DINHEIRO,
        MetodoPagamento.PAGAMENTO_NA_ENTREGA,
        MetodoPagamento.RECEBIMENTO_POSTERIOR,
    }:
        raise BaixaPagamentoInvalida("metodo_sem_baixa_manual")
    chave = "baixa-entrega:" + hashlib.sha256(
        f"{contexto.tenant_id}:{contexto.unidade_id}:{pagamento_id}".encode()
    ).hexdigest()
    agora = datetime.now(timezone.utc)
    with UnitOfWorkV1(session_factory) as uow:
        pagamento = uow.pagamentos.buscar_pagamento(
            contexto.tenant_id, contexto.unidade_id, pagamento_id
        )
        if pagamento is None:
            raise LookupError("pagamento_nao_encontrado")
        if pagamento.saldo.valor == 0:
            return ResultadoBaixaPagamento(
                pedido_id=pedido_id,
                pagamento_id=pagamento_id,
                pagamento_status=pagamento.status.value,
                metodo=metodo.value,
                forma_rotulo=detalhes.get("forma_rotulo"),
                idempotente=True,
            )
        resultado = confirmar_pagamento(
            contexto=contexto,
            repositorio=uow.pagamentos,
            pagamento_id=pagamento_id,
            valor=pagamento.saldo,
            # Legado "pagamento na entrega" baixa como dinheiro recebido.
            metodo=MetodoPagamento.DINHEIRO,
            idempotency_key=chave,
            expected_version=pagamento.versao,
            timestamp=agora,
        )
        if not resultado.idempotente:
            uow.registrar_efeitos(
                eventos=resultado.eventos, auditorias=resultado.auditorias
            )
        finalizar_pagamento_liquidado_em_transacao(
            recursos=uow.recursos,
            pagamento=resultado.pagamento,
            timestamp=agora,
        )
        uow.commit()
        return ResultadoBaixaPagamento(
            pedido_id=pedido_id,
            pagamento_id=pagamento_id,
            pagamento_status=resultado.pagamento.status.value,
            metodo=metodo.value,
            forma_rotulo=detalhes.get("forma_rotulo"),
            idempotente=resultado.idempotente,
        )
