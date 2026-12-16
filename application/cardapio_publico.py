"""Autoridade publica configuravel e indexada do Cardapio Digital V1.

O navegador conhece somente um ``public_id`` opaco. A traducao para tenant/unidade
ocorre no servidor por lookup indexado e, a partir desse escopo confiavel, reutiliza
a projecao canonica de catalogo do Delivery. O slug e configuravel e apenas visual.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from application.checkout import (
    ComandoCheckoutV1,
    ResultadoCheckoutV1,
    executar_checkout_v1,
)
from core.assistente_atendimento.atendimento_modelos import (
    CobrancaOnlineAtendimento,
    MomentoPagamentoAtendimento,
    OpcoesPagamentoAtendimento,
    PagadorAtendimento,
)
from core.delivery.modelos import ProdutoDelivery
from core.dominio.dinheiro import Dinheiro
from core.dominio.enums import CanalAtendimento, OrigemPedido, PedidoStatus
from core.dominio.ids import (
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
from core.seguranca.permissoes import Permissao
from infra.administracao.modelos_orm import EmpresaAdminORM, UnidadeAdminORM
from infra.cardapio_publico.repositorio_sqlalchemy import (
    PublicacaoCardapioPersistida,
    RepositorioCardapioPublicoSQLAlchemy,
)
from infra.delivery.catalogo_sqlalchemy import CatalogoDeliverySQLAlchemy
from infra.transacoes.uow import UnitOfWorkV1

_SLUG_INVALIDO = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class CardapioPublicoV1:
    publicacao: PublicacaoCardapioPersistida
    nome_empresa: str
    nome_unidade: str
    tipo_unidade: str
    catalogo: tuple[ProdutoDelivery, ...]
    # D4: só o que a unidade cobra de verdade (gateway homologado).
    opcoes_pagamento: OpcoesPagamentoAtendimento = field(
        default_factory=OpcoesPagamentoAtendimento.somente_na_entrega
    )


@dataclass(frozen=True)
class ItemAutosservicoV1:
    produto_id: str
    quantidade: int


@dataclass(frozen=True)
class ResultadoAutosservicoV1:
    checkout: ResultadoCheckoutV1
    public_id: str
    metodo_pagamento: MetodoPagamento | None = None
    momento_pagamento: MomentoPagamentoAtendimento | None = None
    cobranca: CobrancaOnlineAtendimento | None = None
    cobranca_erro: str | None = None


@dataclass(frozen=True)
class StatusPedidoPublicoV1:
    pedido_id: str
    pedido_status: str
    total: Decimal
    pagamento_id: str | None
    pagamento_status: str | None
    metodo_pagamento: str | None
    momento_pagamento: str | None
    forma_rotulo: str | None
    troco_para: str | None
    status_cobranca: str | None = None


def normalizar_slug_publico(valor: str) -> str:
    bruto = unicodedata.normalize("NFKD", str(valor).strip())
    ascii_texto = bruto.encode("ascii", "ignore").decode("ascii").casefold()
    slug = _SLUG_INVALIDO.sub("-", ascii_texto).strip("-")
    if len(slug) < 3 or len(slug) > 80:
        raise ValueError("cardapio_publico.slug_invalido")
    return slug


def consultar_publicacao(
    *, session: Session, tenant_id: str, unidade_id: str
) -> PublicacaoCardapioPersistida | None:
    return RepositorioCardapioPublicoSQLAlchemy(session).obter_por_escopo(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )


def salvar_publicacao(
    *,
    session: Session,
    tenant_id: str,
    unidade_id: str,
    slug: str,
    publicada: bool,
    versao_esperada: int,
) -> PublicacaoCardapioPersistida:
    return RepositorioCardapioPublicoSQLAlchemy(session).salvar(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        slug=normalizar_slug_publico(slug),
        publicada=bool(publicada),
        versao_esperada=versao_esperada,
    )


def configurar_publicacao(
    *,
    session_factory: Callable[[], Session],
    tenant_id: str,
    unidade_id: str,
    slug: str,
    publicada: bool,
    versao_esperada: int,
) -> PublicacaoCardapioPersistida:
    """Persiste configuracao publica pelo owner transacional canônico da Application."""

    with UnitOfWorkV1(session_factory) as uow:
        session = uow.session
        if session is None:
            raise RuntimeError("cardapio_publico.uow_sem_session")
        publicacao = salvar_publicacao(
            session=session,
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            slug=slug,
            publicada=publicada,
            versao_esperada=versao_esperada,
        )
        uow.commit()
        return publicacao


def resolver_cardapio_publico(
    *, session: Session, public_id: str
) -> CardapioPublicoV1 | None:
    referencia = str(public_id).strip()
    if len(referencia) != 32 or not all(c in "0123456789abcdef" for c in referencia):
        return None

    publicacao = RepositorioCardapioPublicoSQLAlchemy(session).obter_por_public_id(
        public_id=referencia
    )
    if publicacao is None or not publicacao.publicada:
        return None

    unidade = session.get(
        UnidadeAdminORM,
        (publicacao.tenant_id, publicacao.unidade_id),
    )
    empresa = session.get(EmpresaAdminORM, publicacao.tenant_id)
    if unidade is None or empresa is None or not unidade.ativa or not empresa.ativa:
        return None

    catalogo = CatalogoDeliverySQLAlchemy(session).listar(
        tenant_id=publicacao.tenant_id,
        unidade_id=publicacao.unidade_id,
    )
    from application.cobranca_online import resolver_opcoes_cobranca

    return CardapioPublicoV1(
        publicacao=publicacao,
        nome_empresa=empresa.nome_exibicao,
        nome_unidade=unidade.nome_fantasia,
        tipo_unidade=unidade.tipo,
        catalogo=tuple(produto for produto in catalogo if produto.ativo),
        opcoes_pagamento=resolver_opcoes_cobranca(
            session=session,
            tenant_id=publicacao.tenant_id,
            unidade_id=publicacao.unidade_id,
        ),
    )


def _id_deterministico(prefixo: str, raiz: str) -> str:
    digest = hashlib.sha256(raiz.encode("utf-8")).hexdigest()[:24]
    return f"{prefixo}-{digest}"


def executar_autosservico_publico(
    *,
    session_factory: Callable[[], Session],
    public_id: str,
    itens: tuple[ItemAutosservicoV1, ...],
    metodo_pagamento: MetodoPagamento,
    idempotency_key: str,
    momento_pagamento: MomentoPagamentoAtendimento | None = None,
    troco_para: Decimal | None = None,
    pagador: PagadorAtendimento | None = None,
    adapter_factories: dict | None = None,
) -> ResultadoAutosservicoV1:
    """Cria pedido publico pela mesma fronteira transacional do Checkout V1.

    O cliente nunca informa tenant/unidade/preco. O escopo e os snapshots de preco
    sao reconstruidos exclusivamente do ``public_id`` publicado e do catalogo
    canonico da unidade.
    """

    chave = idempotency_key.strip()
    if len(chave) < 8 or len(chave) > 120:
        raise ValueError("cardapio_publico.idempotency_key_invalida")
    if not itens:
        raise ValueError("cardapio_publico.pedido_sem_itens")

    with session_factory() as session:
        cardapio = resolver_cardapio_publico(session=session, public_id=public_id)
        if cardapio is None:
            raise LookupError("cardapio_publico_indisponivel")
        produtos = {produto.produto_id: produto for produto in cardapio.catalogo}

    tenant_id = cardapio.publicacao.tenant_id
    unidade_id = cardapio.publicacao.unidade_id

    # D4: separar quando paga de como paga; online só com gateway
    # homologado em produção. Sem isso, erro honesto (nada de obrigação
    # Pix morta que nunca cobra).
    momento = momento_pagamento or (
        MomentoPagamentoAtendimento.AGORA
        if metodo_pagamento is MetodoPagamento.PIX
        else MomentoPagamentoAtendimento.NA_ENTREGA
    )
    if metodo_pagamento in {
        MetodoPagamento.PAGAMENTO_NA_ENTREGA,
        MetodoPagamento.RECEBIMENTO_POSTERIOR,
    }:
        momento = MomentoPagamentoAtendimento.NA_ENTREGA
    online = momento is MomentoPagamentoAtendimento.AGORA
    if online and metodo_pagamento not in {
        MetodoPagamento.PIX,
        MetodoPagamento.CARTAO_CREDITO,
    }:
        raise ValueError("cardapio_publico.pagamento_agora_invalido")
    if troco_para is not None and metodo_pagamento is not MetodoPagamento.DINHEIRO:
        raise ValueError("cardapio_publico.troco_somente_dinheiro")
    opcoes = cardapio.opcoes_pagamento
    provedor = None
    if online:
        provedor = (
            opcoes.pix_provedor
            if metodo_pagamento is MetodoPagamento.PIX
            else opcoes.cartao_provedor
        )
        if provedor is None:
            raise ValueError("cardapio_publico.gateway_nao_homologado")
        if opcoes.pagador_exigido(metodo_pagamento) and pagador is None:
            raise ValueError("cardapio_publico.dados_pagador_obrigatorios")
    raiz = f"cardapio-publico:{public_id}:{chave}"
    agora = datetime.now(timezone.utc)
    itens_pedido: list[ItemPedido] = []
    subtotal = Decimal("0.00")
    vistos: set[str] = set()
    for indice, solicitado in enumerate(itens):
        if solicitado.produto_id in vistos:
            raise ValueError("cardapio_publico.produto_duplicado")
        vistos.add(solicitado.produto_id)
        produto = produtos.get(solicitado.produto_id)
        if produto is None:
            raise ValueError("cardapio_publico.produto_indisponivel")
        if solicitado.quantidade < 1 or solicitado.quantidade > 100:
            raise ValueError("cardapio_publico.quantidade_invalida")
        if Decimal(solicitado.quantidade) > produto.estoque_disponivel:
            raise ValueError("cardapio_publico.estoque_insuficiente")
        preco = Dinheiro(produto.preco)
        total_item = preco * solicitado.quantidade
        subtotal += total_item.valor
        itens_pedido.append(
            ItemPedido(
                id=PedidoItemId(_id_deterministico("item", f"{raiz}:{indice}")),
                tenant_id=TenantId(tenant_id),
                unidade_id=UnidadeId(unidade_id),
                produto_id=ProdutoId(produto.produto_id),
                nome_produto=produto.nome,
                quantidade=QuantidadeItem(solicitado.quantidade),
                preco_unitario=preco,
                subtotal=total_item,
                ficha_versao=str(produto.versao),
            )
        )

    total = Dinheiro(subtotal)
    if troco_para is not None and troco_para < total.valor:
        raise ValueError("cardapio_publico.troco_inferior_total")
    rotulos = {
        (MetodoPagamento.PIX, MomentoPagamentoAtendimento.AGORA): "Pix agora",
        (
            MetodoPagamento.CARTAO_CREDITO,
            MomentoPagamentoAtendimento.AGORA,
        ): "cartão agora (link seguro)",
        (
            MetodoPagamento.DINHEIRO,
            MomentoPagamentoAtendimento.NA_ENTREGA,
        ): "dinheiro na entrega/retirada",
        (
            MetodoPagamento.CARTAO_CREDITO,
            MomentoPagamentoAtendimento.NA_ENTREGA,
        ): "cartão de crédito na maquininha",
        (
            MetodoPagamento.CARTAO_DEBITO,
            MomentoPagamentoAtendimento.NA_ENTREGA,
        ): "cartão de débito na maquininha",
    }
    forma_rotulo = rotulos.get(
        (metodo_pagamento, momento), "pagamento na entrega/retirada"
    )
    observacoes = (
        ObservacaoPedido(
            id=_id_deterministico("obs", f"{raiz}:pagamento"),
            tenant_id=TenantId(tenant_id),
            unidade_id=UnidadeId(unidade_id),
            texto=(
                f"{forma_rotulo}: aguardando confirmação do pagamento; "
                "não liberar para a cozinha antes."
                if online
                else f"Pagamento na entrega/retirada: {forma_rotulo}."
                + (
                    f" Troco para R$ {troco_para:.2f}."
                    if troco_para is not None
                    else ""
                )
                + " Baixa manual no caixa/entrega."
            ),
            criado_em=agora,
        ),
    )
    pedido = Pedido.novo(
        id=PedidoId(_id_deterministico("ped", raiz)),
        tenant_id=TenantId(tenant_id),
        unidade_id=UnidadeId(unidade_id),
        origem=OrigemPedido.DELIVERY_PROPRIO,
        canal=CanalAtendimento.DELIVERY_PROPRIO,
        status=PedidoStatus.RASCUNHO,
        cliente_id=None,
        criado_em=agora,
        atualizado_em=agora,
        versao=1,
        correlation_id=CorrelationId(_id_deterministico("cor", raiz)),
        idempotency_key=IdempotencyKey(raiz),
        subtotal=total,
        descontos=Dinheiro(Decimal("0.00")),
        taxas=Dinheiro(Decimal("0.00")),
        total=total,
        itens=tuple(itens_pedido),
        observacoes=observacoes,
    )
    contexto = ContextoExecucao(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        usuario_id="cardapio-publico",
        papeis=frozenset(),
        permissoes=frozenset({Permissao.PEDIDO_CRIAR}),
        correlation_id=str(pedido.correlation_id),
        solicitado_em=agora,
        origem="cardapio_publico_autosservico_v1",
        unidades_permitidas=frozenset({unidade_id}),
    )
    detalhes: list[tuple[str, str]] = [
        ("momento_pagamento", momento.value),
        ("forma_rotulo", forma_rotulo),
        ("origem_cobranca", "cardapio"),
    ]
    if troco_para is not None:
        detalhes.append(("troco_para", str(troco_para)))
    pagamento_id = (
        _id_deterministico("pag", raiz) if total.valor > 0 else None
    )
    comando = ComandoCheckoutV1(
        pedido=pedido,
        timestamp=agora,
        pagamento_id=pagamento_id,
        metodo_pagamento=metodo_pagamento if total.valor > 0 else None,
        provedor_pagamento=provedor,
        recebimento_posterior=not online,
        detalhes_pagamento=tuple(detalhes),
    )
    checkout = executar_checkout_v1(
        comando=comando,
        contexto=contexto,
        session_factory=session_factory,
    )
    cobranca = None
    cobranca_erro = None
    if online and pagamento_id is not None and checkout.pagamento is not None:
        from application.cobranca_online import (
            ErroCobrancaOnline,
            iniciar_cobranca_online,
        )

        try:
            cobranca = iniciar_cobranca_online(
                session_factory=session_factory,
                contexto=contexto,
                pagamento_id=pagamento_id,
                pagador=pagador,
                adapter_factories=adapter_factories,
            )
        except ErroCobrancaOnline as exc:
            # Pedido guardado; front oferece tentar de novo/trocar forma.
            cobranca_erro = str(exc)
    return ResultadoAutosservicoV1(
        checkout=checkout,
        public_id=public_id,
        metodo_pagamento=metodo_pagamento,
        momento_pagamento=momento,
        cobranca=cobranca,
        cobranca_erro=cobranca_erro,
    )


def _contexto_publico(
    *, tenant_id: str, unidade_id: str, correlation_id: str
) -> ContextoExecucao:
    return ContextoExecucao(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        usuario_id="cardapio-publico",
        papeis=frozenset(),
        permissoes=frozenset({Permissao.PEDIDO_CRIAR}),
        correlation_id=correlation_id,
        solicitado_em=datetime.now(timezone.utc),
        origem="cardapio_publico_autosservico_v1",
        unidades_permitidas=frozenset({unidade_id}),
    )


def consultar_status_pedido_publico(
    *,
    session_factory: Callable[[], Session],
    public_id: str,
    pedido_id: str,
    adapter_factories: dict | None = None,
) -> StatusPedidoPublicoV1:
    """Status do pedido do cardápio (polling do cliente).

    O ``pedido_id`` é derivado por hash de public_id + chave de
    idempotência do cliente: conhecê-lo é a capability; a resposta não
    traz PII nem escopo. Pagamento online pendente é verificado de
    forma autoritativa no provedor (confirma só se ele disser pago).
    """
    from sqlalchemy import select

    from application.cobranca_online import (
        ErroCobrancaOnline,
        detalhes_pagamento_pedido,
        verificar_cobranca_online,
    )
    from core.pedidos.modelos_orm import PedidoORM

    with session_factory() as session:
        cardapio = resolver_cardapio_publico(session=session, public_id=public_id)
        if cardapio is None:
            raise LookupError("cardapio_publico_indisponivel")
        tenant_id = cardapio.publicacao.tenant_id
        unidade_id = cardapio.publicacao.unidade_id
        pedido = session.scalar(
            select(PedidoORM).where(
                PedidoORM.tenant_id == tenant_id,
                PedidoORM.unidade_id == unidade_id,
                PedidoORM.id == pedido_id,
            )
        )
        if pedido is None:
            raise LookupError("pedido_publico_indisponivel")
        detalhes = detalhes_pagamento_pedido(
            session=session,
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            pedido_id=pedido_id,
        )
        total = Decimal(str(pedido.total))
        pedido_status = str(pedido.status)

    status_cobranca = None
    if (
        detalhes is not None
        and detalhes["status"] == "pendente"
        and detalhes["momento"] == MomentoPagamentoAtendimento.AGORA.value
        and detalhes["pagamento_id"]
    ):
        try:
            verificacao = verificar_cobranca_online(
                session_factory=session_factory,
                contexto=_contexto_publico(
                    tenant_id=tenant_id,
                    unidade_id=unidade_id,
                    correlation_id=f"cardapio-status:{pedido_id}",
                ),
                pagamento_id=str(detalhes["pagamento_id"]),
                adapter_factories=adapter_factories,
            )
            status_cobranca = verificacao.status_cobranca
            pedido_status = verificacao.pedido_status
            detalhes = {**detalhes, "status": verificacao.pagamento_status}
        except ErroCobrancaOnline:
            status_cobranca = "pendente"
    return StatusPedidoPublicoV1(
        pedido_id=pedido_id,
        pedido_status=pedido_status,
        total=total,
        pagamento_id=detalhes["pagamento_id"] if detalhes else None,
        pagamento_status=detalhes["status"] if detalhes else None,
        metodo_pagamento=detalhes["metodo"] if detalhes else None,
        momento_pagamento=detalhes.get("momento") if detalhes else None,
        forma_rotulo=detalhes.get("forma_rotulo") if detalhes else None,
        troco_para=detalhes.get("troco_para") if detalhes else None,
        status_cobranca=status_cobranca,
    )


def trocar_forma_pedido_publico(
    *,
    session_factory: Callable[[], Session],
    public_id: str,
    pedido_id: str,
    metodo_pagamento: MetodoPagamento,
    momento_pagamento: MomentoPagamentoAtendimento,
    idempotency_key: str,
    troco_para: Decimal | None = None,
    pagador: PagadorAtendimento | None = None,
    adapter_factories: dict | None = None,
):
    """Troca a forma do pedido do cardápio sem perder o pedido (D4)."""
    from application.cobranca_online import (
        detalhes_pagamento_pedido,
        trocar_forma_pagamento,
    )

    chave = idempotency_key.strip()
    if len(chave) < 8 or len(chave) > 120:
        raise ValueError("cardapio_publico.idempotency_key_invalida")
    with session_factory() as session:
        cardapio = resolver_cardapio_publico(session=session, public_id=public_id)
        if cardapio is None:
            raise LookupError("cardapio_publico_indisponivel")
        tenant_id = cardapio.publicacao.tenant_id
        unidade_id = cardapio.publicacao.unidade_id
        detalhes = detalhes_pagamento_pedido(
            session=session,
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            pedido_id=pedido_id,
        )
        if detalhes is None:
            raise LookupError("pedido_publico_indisponivel")
    return trocar_forma_pagamento(
        session_factory=session_factory,
        contexto=_contexto_publico(
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            correlation_id=f"cardapio-troca:{pedido_id}",
        ),
        pedido_id=pedido_id,
        pagamento_id_atual=str(detalhes["pagamento_id"]),
        metodo=metodo_pagamento,
        momento=momento_pagamento,
        idempotency_key=chave,
        troco_para=troco_para,
        pagador=pagador,
        origem="cardapio",
        adapter_factories=adapter_factories,
    )
