"""Checkout canônico da V1.

Canais como PDV, Assistente de Atendimento, Salão, Delivery e marketplaces devem entrar por esta
fronteira. Pedido/Pagamento preservam a identidade do operador/canal, enquanto
efeitos internos recebem somente a permissão estrita necessária dentro do mesmo
tenant, unidade e contexto auditável do operador/canal.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy.orm import Session

from application.order_result_orchestrator import (
    orquestrar_resultado_pagamento_em_transacao,
)
from core.dominio.dinheiro import Dinheiro
from core.dominio.enums import OrigemPedido, PagamentoStatus, PedidoStatus
from core.dominio.erros import ConflitoIdempotencia
from core.dominio.ids import IdempotencyKey
from core.dominio.pedidos import Pedido
from core.estoque.modelos import ResultadoReserva, SnapshotFichaEstoque
from core.estoque.servicos import reservar_estoque
from core.pagamentos.modelos import MetodoPagamento, ResultadoPagamento
from core.pagamentos.servicos import confirmar_pagamento, criar_obrigacao_pagamento
from core.pedidos.servicos import (
    ResultadoPedidoAutoritativo,
    registrar_novo_pedido,
    transicionar_pedido,
)
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.transacoes.uow import RecursosTransacionaisV1, UnitOfWorkV1


class CheckoutInvalido(ValueError):
    """Comando de checkout inconsistente antes de tocar persistência."""


@dataclass(frozen=True, kw_only=True)
class ComandoCheckoutV1:
    pedido: Pedido
    timestamp: datetime
    pagamento_id: str | None
    metodo_pagamento: MetodoPagamento | None
    snapshot_estoque: SnapshotFichaEstoque | None = None
    provedor_pagamento: str | None = None
    recebimento_posterior: bool = False
    valor_recebido: Dinheiro | None = None
    # D4: momento/forma/troco gravados na obrigação (entregador/caixa/Central).
    detalhes_pagamento: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ResultadoCheckoutV1:
    pedido: ResultadoPedidoAutoritativo
    pagamento: ResultadoPagamento | None
    reserva: ResultadoReserva | None
    aguardando_confirmacao: ResultadoPedidoAutoritativo
    status_final: PedidoStatus | None = None


def _validar(comando: ComandoCheckoutV1, contexto: ContextoExecucao) -> None:
    pedido = comando.pedido
    if pedido.status is not PedidoStatus.RASCUNHO:
        raise CheckoutInvalido("checkout exige pedido em rascunho")
    if (
        str(pedido.tenant_id) != contexto.tenant_id
        or str(pedido.unidade_id) != contexto.unidade_id
    ):
        raise CheckoutInvalido("pedido fora do tenant/unidade do checkout")
    if pedido.total.valor < 0:
        raise CheckoutInvalido("total do pedido não pode ser negativo")
    if (
        comando.snapshot_estoque is not None
        and comando.snapshot_estoque.pedido_id != str(pedido.id)
    ):
        raise CheckoutInvalido("snapshot de estoque pertence a outro pedido")
    if pedido.total.valor > 0 and (
        not comando.pagamento_id or comando.metodo_pagamento is None
    ):
        raise CheckoutInvalido("pedido com valor exige obrigação de pagamento")
    if pedido.total.valor == 0 and (
        comando.pagamento_id or comando.metodo_pagamento is not None
    ):
        raise CheckoutInvalido("pedido zerado não deve criar obrigação financeira")


def _contexto_efeito_checkout(
    contexto: ContextoExecucao, permissao: Permissao
) -> ContextoExecucao:
    """Vincula uma autoridade interna estreita ao ator e Active Scope originais."""

    return replace(
        contexto,
        permissoes=frozenset({permissao}),
        unidades_permitidas=frozenset({contexto.unidade_id}),
        identidade_sistema=False,
        motivo_sistema=None,
    )


def executar_checkout_em_transacao(
    *,
    comando: ComandoCheckoutV1,
    contexto: ContextoExecucao,
    recursos: RecursosTransacionaisV1,
) -> ResultadoCheckoutV1:
    """Executa o checkout na Session recebida; o chamador continua dono do commit."""

    _validar(comando, contexto)
    pedido = comando.pedido
    raiz = str(pedido.idempotency_key)

    criado = registrar_novo_pedido(
        pedido=pedido,
        contexto=contexto,
        repositorio=recursos.pedidos,
        outbox=recursos.outbox,
        auditoria=recursos.auditoria,
    )

    pagamento: ResultadoPagamento | None = None
    if pedido.total.valor > 0:
        pagamento_id = comando.pagamento_id
        metodo_pagamento = comando.metodo_pagamento
        if pagamento_id is None or metodo_pagamento is None:
            raise CheckoutInvalido("pedido com valor exige obrigação de pagamento")
        pagamento = criar_obrigacao_pagamento(
            contexto=_contexto_efeito_checkout(
                contexto, Permissao.PAGAMENTO_REGISTRAR
            ),
            repositorio=recursos.pagamentos,
            pagamento_id=pagamento_id,
            pedido_id=str(pedido.id),
            valor_previsto=pedido.total,
            metodo=metodo_pagamento,
            idempotency_key=f"{raiz}:pagamento",
            timestamp=comando.timestamp,
            provedor=comando.provedor_pagamento,
            recebimento_posterior=comando.recebimento_posterior,
            detalhes=comando.detalhes_pagamento,
        )
        if not pagamento.idempotente:
            recursos.registrar_efeitos(
                eventos=pagamento.eventos,
                auditorias=pagamento.auditorias,
            )

    reserva: ResultadoReserva | None = None
    if comando.snapshot_estoque is not None:
        reserva = reservar_estoque(
            contexto=_contexto_efeito_checkout(
                contexto, Permissao.ESTOQUE_RESERVAR
            ),
            repositorio=recursos.estoque,
            pedido_id=str(pedido.id),
            pedido_version=pedido.versao,
            snapshot_ficha=comando.snapshot_estoque,
            idempotency_key=f"{raiz}:estoque",
        )
        if not reserva.idempotente:
            recursos.registrar_efeitos(
                eventos=reserva.eventos,
                auditorias=reserva.auditorias,
            )

    aguardando = transicionar_pedido(
        tenant_id=pedido.tenant_id,
        unidade_id=pedido.unidade_id,
        pedido_id=pedido.id,
        destino=PedidoStatus.AGUARDANDO_CONFIRMACAO,
        versao_esperada=pedido.versao,
        idempotency_key=IdempotencyKey(f"{raiz}:aguardando_confirmacao"),
        contexto=_contexto_efeito_checkout(contexto, Permissao.PEDIDO_ALTERAR),
        repositorio=recursos.pedidos,
        outbox=recursos.outbox,
        auditoria=recursos.auditoria,
        timestamp=comando.timestamp,
        precondicoes={"itens_validos": bool(pedido.itens), "precos_calculados": True},
        metadata={
            "pagamento_criado": pagamento is not None,
            "estoque_reservado": reserva is not None,
        },
    )
    return ResultadoCheckoutV1(criado, pagamento, reserva, aguardando)


def confirmar_checkout_sem_obrigacao_financeira_em_transacao(
    *,
    checkout: ResultadoCheckoutV1,
    contexto: ContextoExecucao,
    recursos: RecursosTransacionaisV1,
    timestamp: datetime,
) -> ResultadoPedidoAutoritativo:
    """Confirma pedido zerado sem inventar Pagamento/VendaFinanceira.

    O saldo econômico já foi resolvido antes do checkout (por exemplo, cashback
    cobrindo integralmente o pedido). A transição continua auditada, idempotente
    e na mesma UoW que Pedido/Estoque/projeções.
    """

    pedido = checkout.aguardando_confirmacao.pedido
    if pedido.total.valor != 0:
        raise CheckoutInvalido("checkout sem obrigação exige pedido zerado")
    if checkout.pagamento is not None:
        raise CheckoutInvalido("pedido zerado não pode possuir pagamento")
    if pedido.status is not PedidoStatus.AGUARDANDO_CONFIRMACAO:
        raise CheckoutInvalido("pedido zerado deve aguardar confirmação")

    return transicionar_pedido(
        tenant_id=pedido.tenant_id,
        unidade_id=pedido.unidade_id,
        pedido_id=pedido.id,
        destino=PedidoStatus.CONFIRMADO,
        versao_esperada=pedido.versao,
        idempotency_key=IdempotencyKey(
            f"{pedido.idempotency_key}:confirmado_sem_pagamento"
        ),
        contexto=_contexto_efeito_checkout(contexto, Permissao.PEDIDO_ALTERAR),
        repositorio=recursos.pedidos,
        outbox=recursos.outbox,
        auditoria=recursos.auditoria,
        timestamp=timestamp,
        precondicoes={"dados_confirmados": True},
        metadata={
            "origem_derivada": "saldo_zero_sem_obrigacao",
            "pagamento_criado": False,
            "estoque_reservado": checkout.reserva is not None,
        },
    )


def _semantica_pedido(pedido: Pedido) -> tuple[object, ...]:
    return (
        str(pedido.tenant_id),
        str(pedido.unidade_id),
        str(pedido.idempotency_key),
        str(pedido.cliente_id) if pedido.cliente_id else None,
        str(pedido.subtotal.valor),
        str(pedido.descontos.valor),
        str(pedido.taxas.valor),
        str(pedido.total.valor),
        tuple(
            (
                str(item.produto_id) if item.produto_id else None,
                item.nome_produto,
                item.quantidade.valor,
                str(item.preco_unitario.valor),
                str(item.subtotal.valor),
                item.observacao,
            )
            for item in pedido.itens
        ),
    )


def _confirmar_dinheiro_no_checkout(
    *,
    resultado: ResultadoCheckoutV1,
    comando: ComandoCheckoutV1,
    contexto: ContextoExecucao,
    recursos: RecursosTransacionaisV1,
    recebido: Dinheiro,
) -> ResultadoCheckoutV1:
    if resultado.pagamento is None:
        return resultado
    pagamento = resultado.pagamento.pagamento
    if resultado.pedido.idempotente and pagamento.status is not PagamentoStatus.PAGO:
        raise ConflitoIdempotencia("checkout pendente exige reconciliacao")
    confirmado = confirmar_pagamento(
        contexto=contexto,
        repositorio=recursos.pagamentos,
        pagamento_id=pagamento.id,
        valor=comando.pedido.total,
        metodo=MetodoPagamento.DINHEIRO,
        idempotency_key=f"{comando.pedido.idempotency_key}:dinheiro",
        expected_version=pagamento.versao,
        timestamp=comando.timestamp,
        valor_recebido=recebido,
    )
    if not confirmado.idempotente:
        recursos.registrar_efeitos(
            eventos=confirmado.eventos, auditorias=confirmado.auditorias
        )
    finalizado = orquestrar_resultado_pagamento_em_transacao(
        recursos=recursos,
        pagamento=confirmado.pagamento,
        timestamp=comando.timestamp,
    )
    if not finalizado.finalizado or finalizado.pedido_status is None:
        raise CheckoutInvalido("venda_em_dinheiro_nao_finalizada")
    return replace(resultado, pagamento=confirmado, status_final=finalizado.pedido_status)


def executar_checkout_v1(
    *,
    comando: ComandoCheckoutV1,
    contexto: ContextoExecucao,
    session_factory: Callable[[], Session],
) -> ResultadoCheckoutV1:
    """Registra checkout inteiro ou nada; replays usam as mesmas chaves derivadas."""
    pedido = comando.pedido
    valor_recebido = comando.valor_recebido
    if valor_recebido is not None:
        if pedido.total.valor > 0 and comando.metodo_pagamento is not MetodoPagamento.DINHEIRO:
            raise CheckoutInvalido("valor_recebido_exige_dinheiro")
        if valor_recebido.valor < pedido.total.valor:
            raise CheckoutInvalido("valor_recebido_insuficiente")

    with UnitOfWorkV1(session_factory) as uow:
        recursos = uow.recursos
        executar = executar_checkout_em_transacao
        if valor_recebido is not None and recursos.pedidos.buscar(
            pedido.tenant_id, pedido.unidade_id, pedido.id
        ) is None:
            # O cutover reutiliza o checkout em transação para compor a reserva.
            from application.catalogo_estoque_cutover import (
                executar_checkout_com_ficha_estoque_em_transacao,
            )

            executar = executar_checkout_com_ficha_estoque_em_transacao
        resultado = executar(comando=comando, contexto=contexto, recursos=recursos)
        if (
            resultado.pedido.idempotente
            and resultado.pagamento is not None
            and (
                resultado.pagamento.pagamento.metodo != comando.metodo_pagamento
                or (
                    comando.provedor_pagamento is not None
                    and resultado.pagamento.pagamento.provedor != comando.provedor_pagamento
                )
            )
        ):
            raise ConflitoIdempotencia("metodo_ou_provedor_divergente_no_replay")
        if (
            pedido.origem is OrigemPedido.PDV
            and resultado.pedido.idempotente
            and _semantica_pedido(resultado.pedido.pedido) != _semantica_pedido(pedido)
        ):
            raise ConflitoIdempotencia("payload divergente para a mesma idempotency_key")
        if valor_recebido is not None:
            resultado = _confirmar_dinheiro_no_checkout(
                resultado=resultado, comando=comando, contexto=contexto,
                recursos=recursos, recebido=valor_recebido,
            )
        uow.commit()
        return resultado
