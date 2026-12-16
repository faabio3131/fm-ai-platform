"""Adapter canônico do Agente de Atendimento para application.checkout."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from application.assistente_delivery_convergence import (
    executar_checkout_assistente_convergente_v1,
)
from application.checkout import ComandoCheckoutV1, ResultadoCheckoutV1
from core.dominio.dinheiro import Dinheiro
from core.dominio.enums import CanalAtendimento, OrigemPedido, PedidoStatus
from core.dominio.ids import (
    ClienteId,
    CorrelationId,
    IdempotencyKey,
    PedidoId,
    PedidoItemId,
    ProdutoId,
    TenantId,
    UnidadeId,
)
from core.dominio.pedidos import ItemPedido, ObservacaoPedido, Pedido
from core.dominio.tipos import QuantidadeItem
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.contexto import ContextoExecucao

from .atendimento_modelos import (
    CarrinhoAtendimento,
    CobrancaOnlineAtendimento,
    ModalidadePedidoAtendimento,
    MomentoPagamentoAtendimento,
    ResultadoCheckoutAssistente,
)
from .erros import ErroAssistenteAtendimento

ExecutorCheckout = Callable[..., ResultadoCheckoutV1]


def _id_deterministico(chave: str) -> str:
    return str(uuid5(NAMESPACE_URL, chave))


def _mapear_origem_canal(canal: str) -> tuple[OrigemPedido, CanalAtendimento]:
    normalizado = " ".join(canal.casefold().strip().split())

    if normalizado in {"whatsapp", "whatsapp_business"}:
        return OrigemPedido.WHATSAPP, CanalAtendimento.WHATSAPP

    raise ErroAssistenteAtendimento(
        "canal_checkout_nao_suportado",
        canal,
    )


def _recebimento_posterior(
    metodo: MetodoPagamento,
    momento: MomentoPagamentoAtendimento | None,
) -> bool:
    # D4: dinheiro/maquininha na entrega-retirada é recebimento posterior
    # (KDS/entrega liberam após aceite; baixa manual no caixa/entrega).
    if momento is MomentoPagamentoAtendimento.NA_ENTREGA:
        return True
    return metodo in {
        MetodoPagamento.PAGAMENTO_NA_ENTREGA,
        MetodoPagamento.RECEBIMENTO_POSTERIOR,
    }


class CheckoutAssistenteV1:
    """Converte carrinho confirmado em Pedido V1 e usa o checkout autoritativo."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], Session],
        executor: ExecutorCheckout | None = None,
        agora: Callable[[], datetime] | None = None,
        gerar_cobranca: Callable[..., CobrancaOnlineAtendimento] | None = None,
        resolver_provedor: Callable[..., str | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._executor = executor
        self._agora = agora or (lambda: datetime.now(timezone.utc))
        # Portas injetáveis (testes com gateway falso); produção usa o
        # serviço compartilhado de cobrança online (mesma máquina do PDV).
        self._gerar_cobranca = gerar_cobranca
        self._resolver_provedor = resolver_provedor

    def _provedor_online(
        self, contexto: ContextoExecucao, metodo: MetodoPagamento
    ) -> str | None:
        if self._resolver_provedor is not None:
            return self._resolver_provedor(
                contexto=contexto, metodo=metodo
            )
        try:
            from application.cobranca_online import resolver_opcoes_cobranca

            session = self._session_factory()
            try:
                opcoes = resolver_opcoes_cobranca(
                    session=session,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                )
            finally:
                session.close()
        except Exception:  # noqa: BLE001 - sem gateway confiável, não oferece
            return None
        return (
            opcoes.pix_provedor
            if metodo is MetodoPagamento.PIX
            else opcoes.cartao_provedor
        )

    def _disparar_cobranca(
        self,
        *,
        contexto: ContextoExecucao,
        pagamento_id: str,
        carrinho: CarrinhoAtendimento,
    ) -> CobrancaOnlineAtendimento:
        pagador = (
            carrinho.pagamento.pagador if carrinho.pagamento else None
        )
        if self._gerar_cobranca is not None:
            return self._gerar_cobranca(
                contexto=contexto,
                pagamento_id=pagamento_id,
                pagador=pagador,
            )
        from application.cobranca_online import iniciar_cobranca_online

        return iniciar_cobranca_online(
            session_factory=self._session_factory,
            contexto=contexto,
            pagamento_id=pagamento_id,
            pagador=pagador,
        )

    def executar(
        self,
        *,
        contexto: ContextoExecucao,
        carrinho: CarrinhoAtendimento,
        cliente_ref: str,
        canal: str,
        metodo: MetodoPagamento,
        idempotency_key: str,
        endereco_ref: str | None = None,
    ) -> ResultadoCheckoutAssistente:
        if (
            carrinho.tenant_id != contexto.tenant_id
            or carrinho.unidade_id != contexto.unidade_id
        ):
            raise ErroAssistenteAtendimento("carrinho_fora_do_contexto")

        if not cliente_ref.strip() or not idempotency_key.strip():
            raise ErroAssistenteAtendimento("identificador_checkout_obrigatorio")
        if carrinho.modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
            raise ErroAssistenteAtendimento("modalidade_atendimento_invalida")
        if (
            carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
            and carrinho.entrega is None
        ):
            raise ErroAssistenteAtendimento("entrega_nao_cotada")

        origem, canal_dominio = _mapear_origem_canal(canal)
        instante = self._agora()

        if instante.tzinfo is None or instante.utcoffset() is None:
            raise ErroAssistenteAtendimento("timestamp_checkout_sem_timezone")

        chave_raiz = f"assistente:{idempotency_key}"
        pedido_id = _id_deterministico(
            f"{contexto.tenant_id}:{contexto.unidade_id}:{chave_raiz}:pedido"
        )

        tenant_id = TenantId(contexto.tenant_id)
        unidade_id = UnidadeId(contexto.unidade_id)

        if (
            carrinho.pagamento is not None
            and carrinho.pagamento.metodo is not metodo
        ):
            raise ErroAssistenteAtendimento(
                "forma_pagamento_divergente_do_carrinho"
            )

        itens: list[ItemPedido] = []

        for indice, item in enumerate(carrinho.itens, start=1):
            preco = Dinheiro(item.preco_unitario)
            subtotal = Dinheiro(
                item.preco_unitario * Decimal(item.quantidade)
            )

            itens.append(
                ItemPedido(
                    id=PedidoItemId(
                        _id_deterministico(
                            f"{pedido_id}:item:{indice}:{item.produto_id}"
                        )
                    ),
                    tenant_id=tenant_id,
                    unidade_id=unidade_id,
                    produto_id=ProdutoId(item.produto_id),
                    nome_produto=item.nome_produto,
                    quantidade=QuantidadeItem(item.quantidade),
                    preco_unitario=preco,
                    subtotal=subtotal,
                )
            )

        subtotal_pedido = Dinheiro(carrinho.subtotal)
        taxas_pedido = Dinheiro(carrinho.taxa_entrega)
        total_pedido = Dinheiro(carrinho.total)

        observacoes: tuple[ObservacaoPedido, ...] = ()
        if (
            carrinho.pagamento is not None
            and carrinho.pagamento.metodo is MetodoPagamento.DINHEIRO
            and carrinho.pagamento.valor_para_troco is not None
        ):
            try:
                troco_estimado = carrinho.pagamento.troco_estimado(carrinho.total)
            except ValueError as exc:
                raise ErroAssistenteAtendimento(
                    "valor_para_troco_invalido"
                ) from exc
            observacoes = (
                ObservacaoPedido(
                    id=_id_deterministico(f"{pedido_id}:observacao:troco"),
                    tenant_id=tenant_id,
                    unidade_id=unidade_id,
                    texto=(
                        "Pagamento na entrega/retirada: "
                        f"{carrinho.pagamento.rotulo}. "
                        "Troco solicitado para "
                        f"R$ {carrinho.pagamento.valor_para_troco:.2f}; "
                        f"estimativa R$ {troco_estimado:.2f}. "
                        "Baixa manual no caixa/entrega. "
                        "Pagamento ainda não confirmado."
                    ),
                    criado_em=instante,
                ),
            )
        elif carrinho.pagamento is not None:
            if carrinho.pagamento.online:
                texto_obs = (
                    f"{carrinho.pagamento.rotulo}: aguardando confirmação "
                    "do pagamento; não liberar para a cozinha antes."
                )
            else:
                texto_obs = (
                    f"Pagamento na entrega/retirada: "
                    f"{carrinho.pagamento.rotulo}. "
                    "Baixa manual no caixa/entrega."
                )
            observacoes = (
                ObservacaoPedido(
                    id=_id_deterministico(f"{pedido_id}:observacao:pagamento"),
                    tenant_id=tenant_id,
                    unidade_id=unidade_id,
                    texto=texto_obs,
                    criado_em=instante,
                ),
            )

        pedido = Pedido.novo(
            id=PedidoId(pedido_id),
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            origem=origem,
            canal=canal_dominio,
            status=PedidoStatus.RASCUNHO,
            cliente_id=ClienteId(cliente_ref),
            criado_em=instante,
            atualizado_em=instante,
            versao=1,
            correlation_id=CorrelationId(contexto.correlation_id),
            idempotency_key=IdempotencyKey(f"{chave_raiz}:pedido"),
            subtotal=subtotal_pedido,
            descontos=Dinheiro(Decimal(0)),
            taxas=taxas_pedido,
            total=total_pedido,
            itens=tuple(itens),
            observacoes=observacoes,
        )

        pagamento_id = (
            _id_deterministico(
                f"{contexto.tenant_id}:{contexto.unidade_id}:"
                f"{chave_raiz}:pagamento"
            )
            if pedido.total.valor > 0
            else None
        )

        preferencia = carrinho.pagamento
        momento = preferencia.momento if preferencia is not None else None
        online = bool(preferencia is not None and preferencia.online)
        provedor = (
            self._provedor_online(contexto, metodo) if online else None
        )
        detalhes: tuple[tuple[str, str], ...] = ()
        if preferencia is not None:
            itens_detalhe: list[tuple[str, str]] = [
                ("momento_pagamento", preferencia.momento.value),
                ("forma_rotulo", preferencia.rotulo),
                ("origem_cobranca", "atendente"),
            ]
            if preferencia.valor_para_troco is not None:
                itens_detalhe.append(
                    ("troco_para", str(preferencia.valor_para_troco))
                )
            detalhes = tuple(itens_detalhe)
        comando = ComandoCheckoutV1(
            pedido=pedido,
            timestamp=instante,
            pagamento_id=pagamento_id,
            metodo_pagamento=metodo if pedido.total.valor > 0 else None,
            snapshot_estoque=None,
            provedor_pagamento=provedor,
            recebimento_posterior=_recebimento_posterior(metodo, momento),
            detalhes_pagamento=detalhes,
        )

        entrega = None
        if self._executor is not None:
            resultado = self._executor(
                comando=comando,
                contexto=contexto,
                session_factory=self._session_factory,
            )
        else:
            convergencia = executar_checkout_assistente_convergente_v1(
                comando=comando,
                contexto=contexto,
                modalidade=carrinho.modalidade,
                endereco_ref=endereco_ref,
                idempotency_key=idempotency_key,
                session_factory=self._session_factory,
            )
            resultado = convergencia.checkout
            entrega = convergencia.entrega

        pagamento = resultado.pagamento
        reserva = resultado.reserva

        cobranca: CobrancaOnlineAtendimento | None = None
        cobranca_erro: str | None = None
        if online and pagamento is not None and pagamento_id is not None:
            if provedor is None:
                # Verdade na conversa: sem gateway homologado não há
                # cobrança; o cliente escolhe outra forma sem perder nada.
                cobranca_erro = "gateway_nao_homologado"
            else:
                try:
                    cobranca = self._disparar_cobranca(
                        contexto=contexto,
                        pagamento_id=pagamento_id,
                        carrinho=carrinho,
                    )
                except Exception as exc:  # noqa: BLE001 - nunca silêncio
                    codigo = str(exc).strip()
                    cobranca_erro = (
                        codigo
                        if codigo and len(codigo) <= 80
                        else "cobranca_online_falhou"
                    )

        return ResultadoCheckoutAssistente(
            pedido_id=str(resultado.aguardando_confirmacao.pedido.id),
            pedido_status=resultado.aguardando_confirmacao.pedido.status.value,
            pagamento_id=(
                str(pagamento.pagamento.id)
                if pagamento is not None
                else None
            ),
            pagamento_status=(
                pagamento.pagamento.status
                if pagamento is not None
                else None
            ),
            metodo_pagamento=(
                pagamento.pagamento.metodo
                if pagamento is not None
                else None
            ),
            estoque_reservado=(
                reserva is not None
                and reserva.reserva is not None
            ),
            estoque_idempotente=(
                reserva.idempotente
                if reserva is not None
                else None
            ),
            entrega_id=entrega.entrega_id if entrega is not None else None,
            entrega_status=(
                entrega.status.value if entrega is not None else None
            ),
            cobranca=cobranca,
            cobranca_erro=cobranca_erro,
            idempotente=(
                resultado.pedido.idempotente
                and (
                    pagamento is None
                    or pagamento.idempotente
                )
                and (
                    reserva is None
                    or reserva.idempotente
                )
            ),
        )
