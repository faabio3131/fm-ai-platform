"""Cobrança online compartilhada da atendente e do cardápio (D4).

Liga chat/cardápio à mesma máquina de cobrança do PDV, sem duplicar lógica
de gateway: a geração continua em ``application.pdv_*`` (PagBank/Asaas/
PicPay/Pagar.me por unidade) e a confirmação continua autoritativa
(webhook/consulta ao provedor -> ``_confirmar_pagamento_validado`` ->
orquestração Pedido/cozinha). Aqui só resolvemos o que a unidade pode
oferecer, disparamos a geração com contexto estreito próprio (sem
PDV_OPERAR) e traduzimos o resultado para o cliente.

Regra de oferta: só aparece Pix/cartão "agora" com gateway habilitado,
credenciais completas, ambiente de produção e homologação com evidência.
Sem isso, a conversa oferece apenas pagamento na entrega/retirada —
nunca prometer o que não cobra.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from application.pdv_asaas import (
    iniciar_cobranca_asaas_pdv,
    verificar_cobranca_asaas_pdv,
)
from application.pdv_pagarme import (
    iniciar_checkout_pagarme_pdv,
    verificar_checkout_pagarme_pdv,
)
from application.pdv_picpay import (
    iniciar_pix_picpay_pdv,
    verificar_pix_picpay_pdv,
)
from application.pdv_pix_pagbank import (
    iniciar_pix_pagbank_pdv,
    verificar_pix_pagbank_pdv,
)
from core.assistente_atendimento.atendimento_modelos import (
    CobrancaOnlineAtendimento,
    MomentoPagamentoAtendimento,
    OpcoesPagamentoAtendimento,
    PagadorAtendimento,
)
from core.dominio.enums import PagamentoStatus, PedidoStatus
from core.integracoes.catalogo import CATALOGO_V1
from core.integracoes.modelos import AmbienteIntegracao, ErroConfiguracaoServico
from core.pagamentos.asaas import PagadorAsaas
from core.pagamentos.modelos import MetodoPagamento, TipoTransacao
from core.pagamentos.pagbank import ClientePagBank
from core.pagamentos.picpay import PagadorPicPay
from core.pagamentos.servicos import (
    cancelar_pagamento,
    criar_obrigacao_pagamento,
)
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from core.seguranca.segredos import SecretStore
from infra.integracoes.repositorio_sqlalchemy import (
    RepositorioConfiguracoesExternasSQLAlchemy,
)
from infra.seguranca.modelos_orm import CredencialReferenciaORM
from infra.transacoes.uow import UnitOfWorkV1

SessionFactory = Callable[[], Session]

# Preferência determinística quando há mais de um gateway homologado:
# Pix com copia-e-cola primeiro; cartão pelo link que não exige pagador.
_PREFERENCIA_PIX = ("pagbank", "asaas", "picpay", "pagarme")
_PREFERENCIA_CARTAO = ("pagarme", "asaas")
_PERMISSOES_COBRANCA = frozenset({Permissao.PAGAMENTO_REGISTRAR})
_PERMISSOES_VERIFICACAO = frozenset(
    {Permissao.PAGAMENTO_REGISTRAR, Permissao.PAGAMENTO_CONFIRMAR}
)


class ErroCobrancaOnline(ValueError):
    """Falha segura de cobrança online; código estável, sem PII/segredo."""


@dataclass(frozen=True)
class ResultadoVerificacaoCobranca:
    pagamento_id: str
    pedido_id: str
    pedido_status: str
    pagamento_status: str
    # pago | pendente | expirado | recusado | cancelado | divergente
    status_cobranca: str
    provedor: str | None


@dataclass(frozen=True)
class ResultadoTrocaFormaPagamento:
    pedido_id: str
    pedido_status: str
    pagamento_id: str
    pagamento_status: str
    metodo: MetodoPagamento
    momento: MomentoPagamentoAtendimento
    cobranca: CobrancaOnlineAtendimento | None = None
    cobranca_erro: str | None = None
    idempotente: bool = False


def _config_pronta(session: Session, config) -> bool:
    """Gateway pronto para cobrar cliente de verdade nesta unidade."""
    if not config.habilitada:
        return False
    if config.ambiente is not AmbienteIntegracao.PRODUCAO:
        return False
    if not config.homologada or not (
        config.evidencia_homologacao_ref
        and config.evidencia_homologacao_ref.strip()
    ):
        return False
    try:
        especificacao = CATALOGO_V1.obter(config.servico, config.provedor)
    except ErroConfiguracaoServico:
        return False
    if not especificacao.runtime_operacional:
        return False
    parametros = config.parametros
    if any(
        nome not in parametros or parametros[nome] in (None, "")
        for nome in especificacao.parametros_obrigatorios
    ):
        return False
    if not especificacao.credenciais_obrigatorias.issubset(
        config.credenciais.keys()
    ):
        return False
    if config.provedor == "pagbank":
        # O runtime PagBank usa ambiente global + referência de credencial;
        # sem produção global e referência ativa, não oferece ao cliente.
        if os.getenv("FM_AI_PAGBANK_ENV", "sandbox").strip().lower() != (
            "production"
        ):
            return False
        referencia = session.scalar(
            select(CredencialReferenciaORM.id).where(
                CredencialReferenciaORM.tenant_id == config.tenant_id,
                CredencialReferenciaORM.unidade_id == config.unidade_id,
                CredencialReferenciaORM.provedor == "pagbank",
                CredencialReferenciaORM.finalidade == "api_token",
                CredencialReferenciaORM.ativa.is_(True),
            ).limit(1)
        )
        if referencia is None:
            return False
    return True


def resolver_opcoes_cobranca(
    *,
    session: Session,
    tenant_id: str,
    unidade_id: str,
) -> OpcoesPagamentoAtendimento:
    """O que a unidade pode oferecer agora (fail-closed sem homologação)."""
    try:
        configs = RepositorioConfiguracoesExternasSQLAlchemy(session).listar(
            tenant_id=tenant_id, unidade_id=unidade_id
        )
    except Exception:  # noqa: BLE001 - sem leitura confiável, não oferece
        return OpcoesPagamentoAtendimento.somente_na_entrega()

    def provedor_pronto(servico: str, preferencia: tuple[str, ...]) -> str | None:
        for provedor in preferencia:
            candidatas = [
                c
                for c in configs
                if c.servico == servico and c.provedor == provedor and c.habilitada
            ]
            # Factories exigem configuração única; ambiguidade não oferece.
            if len(candidatas) == 1 and _config_pronta(session, candidatas[0]):
                return provedor
        return None

    pix = provedor_pronto("pagamentos.pix", _PREFERENCIA_PIX)
    cartao = provedor_pronto("pagamentos.cartao", _PREFERENCIA_CARTAO)
    return OpcoesPagamentoAtendimento(
        pix_agora_disponivel=pix is not None,
        cartao_agora_disponivel=cartao is not None,
        pagador_exigido_pix=pix is not None and pix != "pagarme",
        pagador_exigido_cartao=cartao == "asaas",
        pix_provedor=pix,
        cartao_provedor=cartao,
    )


def contexto_cobranca_online(
    *,
    tenant_id: str,
    unidade_id: str,
    correlation_id: str,
    origem: str,
    confirmar: bool = False,
) -> ContextoExecucao:
    """Contexto técnico estreito da cobrança online (sem PDV_OPERAR)."""
    agora = datetime.now(timezone.utc)
    tecnico = ContextoExecucao.sistema(
        identidade="cobranca-online-v1",
        motivo="geração/verificação de cobrança online da atendente/cardápio",
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        correlation_id=correlation_id,
        solicitado_em=agora,
    )
    return replace(
        tecnico,
        permissoes=(
            _PERMISSOES_VERIFICACAO if confirmar else _PERMISSOES_COBRANCA
        ),
        origem=origem,
        unidades_permitidas=frozenset({unidade_id}),
    )


def _expira_em(provedor: str, metodo: MetodoPagamento) -> str | None:
    """Prazo conhecido do provedor; desconhecido não é inventado."""
    agora = datetime.now(timezone.utc)
    if provedor in {"picpay"} or (
        provedor == "pagarme" and metodo is MetodoPagamento.PIX
    ):
        return (agora + timedelta(minutes=15)).isoformat()
    if provedor == "pagarme":
        return (agora + timedelta(minutes=30)).isoformat()
    return None


def _pagador_exigido(provedor: str, metodo: MetodoPagamento) -> bool:
    if metodo is MetodoPagamento.PIX:
        return provedor != "pagarme"
    return provedor == "asaas"


def iniciar_cobranca_online(
    *,
    session_factory: SessionFactory,
    contexto: ContextoExecucao,
    pagamento_id: str,
    pagador: PagadorAtendimento | None = None,
    secret_store: SecretStore | None = None,
    adapter_factories: dict[str, Any] | None = None,
) -> CobrancaOnlineAtendimento:
    """Dispara a mesma geração de cobrança do PDV para a obrigação.

    Levanta ``ErroCobrancaOnline`` com código seguro em qualquer falha;
    quem chama avisa o cliente e oferece outra forma (nunca silêncio).
    """
    factories = adapter_factories or {}
    with UnitOfWorkV1(session_factory) as uow:
        pagamento = uow.pagamentos.buscar_pagamento(
            contexto.tenant_id, contexto.unidade_id, pagamento_id
        )
    if pagamento is None:
        raise ErroCobrancaOnline("pagamento_nao_encontrado")
    if pagamento.metodo not in {
        MetodoPagamento.PIX,
        MetodoPagamento.CARTAO_CREDITO,
    }:
        raise ErroCobrancaOnline("metodo_sem_cobranca_online")
    provedor = (pagamento.provedor or "").strip().casefold()
    if not provedor:
        raise ErroCobrancaOnline("gateway_nao_configurado")
    if pagamento.status is PagamentoStatus.PAGO:
        raise ErroCobrancaOnline("pagamento_ja_confirmado")
    if _pagador_exigido(provedor, pagamento.metodo) and pagador is None:
        raise ErroCobrancaOnline("dados_pagador_obrigatorios")

    ctx = contexto_cobranca_online(
        tenant_id=contexto.tenant_id,
        unidade_id=contexto.unidade_id,
        correlation_id=contexto.correlation_id,
        origem=contexto.origem,
    )
    try:
        if provedor == "pagbank":
            assert pagador is not None
            resultado = iniciar_pix_pagbank_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                cliente=ClientePagBank(
                    nome=pagador.nome,
                    email=pagador.email,
                    tax_id=pagador.documento,
                ),
                session_factory=session_factory,
                secret_store=secret_store,
                adapter_factory=factories.get("pagbank"),
                permissoes_exigidas=_PERMISSOES_COBRANCA,
            )
            cobranca = CobrancaOnlineAtendimento(
                provedor=provedor,
                status_provedor=resultado.status_provedor,
                pix_copia_cola=resultado.pix_copia_cola,
                qr_code_url=resultado.qr_code_url,
                expira_em=_expira_em(provedor, pagamento.metodo),
                idempotente=resultado.idempotente,
            )
        elif provedor == "asaas":
            assert pagador is not None
            resultado = iniciar_cobranca_asaas_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                pagador=PagadorAsaas(
                    nome=pagador.nome,
                    email=pagador.email,
                    documento=pagador.documento,
                ),
                session_factory=session_factory,
                adapter_factory=factories.get("asaas"),
                permissoes_exigidas=_PERMISSOES_COBRANCA,
            )
            cobranca = CobrancaOnlineAtendimento(
                provedor=provedor,
                status_provedor=resultado.status_provedor,
                pix_copia_cola=resultado.pix_copia_cola,
                qr_code_base64=resultado.qr_code_base64,
                pagamento_url=resultado.pagamento_url,
                expira_em=_expira_em(provedor, pagamento.metodo),
                idempotente=resultado.idempotente,
            )
        elif provedor == "picpay":
            assert pagador is not None
            resultado = iniciar_pix_picpay_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                pagador=PagadorPicPay(
                    nome=pagador.nome,
                    email=pagador.email,
                    documento=pagador.documento,
                ),
                session_factory=session_factory,
                adapter_factory=factories.get("picpay"),
                permissoes_exigidas=_PERMISSOES_COBRANCA,
            )
            cobranca = CobrancaOnlineAtendimento(
                provedor=provedor,
                status_provedor=resultado.status_provedor,
                pix_copia_cola=resultado.pix_copia_cola,
                qr_code_base64=resultado.qr_code_base64,
                qr_code_url=resultado.qr_code_url,
                expira_em=_expira_em(provedor, pagamento.metodo),
                idempotente=resultado.idempotente,
            )
        elif provedor == "pagarme":
            resultado = iniciar_checkout_pagarme_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                session_factory=session_factory,
                adapter_factory=factories.get("pagarme"),
                permissoes_exigidas=_PERMISSOES_COBRANCA,
            )
            cobranca = CobrancaOnlineAtendimento(
                provedor=provedor,
                status_provedor=resultado.status_provedor,
                pagamento_url=resultado.pagamento_url,
                expira_em=_expira_em(provedor, pagamento.metodo),
                idempotente=resultado.idempotente,
            )
        else:
            raise ErroCobrancaOnline("gateway_nao_suportado")
    except ErroCobrancaOnline:
        raise
    except Exception as exc:
        codigo = str(exc).strip()
        raise ErroCobrancaOnline(
            codigo if codigo and len(codigo) <= 80 else "cobranca_online_falhou"
        ) from exc
    if (
        pagamento.metodo is MetodoPagamento.PIX
        and not cobranca.pix_copia_cola
        and not cobranca.pagamento_url
    ):
        raise ErroCobrancaOnline("cobranca_pix_sem_codigo")
    if (
        pagamento.metodo is MetodoPagamento.CARTAO_CREDITO
        and not cobranca.pagamento_url
    ):
        raise ErroCobrancaOnline("cobranca_cartao_sem_link")
    return cobranca


def _status_cobranca_normalizado(status_provedor: str) -> str:
    status = status_provedor.strip().casefold()
    if status in {"pago", "paid"}:
        return "pago"
    if status in {"divergente"}:
        return "divergente"
    if status in {"cancelado", "canceled", "cancelled", "expirado", "expired"}:
        return "cancelado"
    if status in {"falhou", "failed", "recusado", "declined", "denied"}:
        return "recusado"
    return "pendente"


def verificar_cobranca_online(
    *,
    session_factory: SessionFactory,
    contexto: ContextoExecucao,
    pagamento_id: str,
    expira_em: str | None = None,
    secret_store: SecretStore | None = None,
    adapter_factories: dict[str, Any] | None = None,
) -> ResultadoVerificacaoCobranca:
    """Consulta autoritativa ao provedor (reconcilia e confirma se pago).

    É a mesma verificação do PDV/webhook: só o provedor confirma. Usada
    quando o cliente diz "já paguei", no polling do cardápio e para
    detectar expiração/recusa e oferecer troca de forma.
    """
    factories = adapter_factories or {}
    with UnitOfWorkV1(session_factory) as uow:
        pagamento = uow.pagamentos.buscar_pagamento(
            contexto.tenant_id, contexto.unidade_id, pagamento_id
        )
        if pagamento is None:
            raise ErroCobrancaOnline("pagamento_nao_encontrado")
        pedido = uow.pedidos.buscar(
            pagamento.tenant_id,  # type: ignore[arg-type]
            pagamento.unidade_id,  # type: ignore[arg-type]
            pagamento.pedido_id,  # type: ignore[arg-type]
        )
        pedido_status = pedido.status.value if pedido else "desconhecido"
        if pagamento.status is PagamentoStatus.PAGO:
            return ResultadoVerificacaoCobranca(
                pagamento_id=pagamento.id,
                pedido_id=pagamento.pedido_id,
                pedido_status=pedido_status,
                pagamento_status=pagamento.status.value,
                status_cobranca="pago",
                provedor=pagamento.provedor,
            )
        provedor = (pagamento.provedor or "").strip().casefold() or None
        metodo = pagamento.metodo
        pedido_id = pagamento.pedido_id

    if provedor is None or metodo not in {
        MetodoPagamento.PIX,
        MetodoPagamento.CARTAO_CREDITO,
    }:
        raise ErroCobrancaOnline("pagamento_sem_cobranca_online")

    ctx = contexto_cobranca_online(
        tenant_id=contexto.tenant_id,
        unidade_id=contexto.unidade_id,
        correlation_id=contexto.correlation_id,
        origem=contexto.origem,
        confirmar=True,
    )
    status_provedor = "pendente"
    try:
        if provedor == "pagbank":
            resultado = verificar_pix_pagbank_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                session_factory=session_factory,
                secret_store=secret_store,
                adapter_factory=factories.get("pagbank"),
                permissoes_exigidas=_PERMISSOES_VERIFICACAO,
            )
            status_provedor = (
                "pago"
                if resultado.get("status_pagamento") == "pago"
                else "pendente"
            )
        elif provedor == "asaas":
            resultado = verificar_cobranca_asaas_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                session_factory=session_factory,
                adapter_factory=factories.get("asaas"),
                permissoes_exigidas=_PERMISSOES_VERIFICACAO,
            )
            status_provedor = resultado.status_provedor
        elif provedor == "picpay":
            resultado = verificar_pix_picpay_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                session_factory=session_factory,
                adapter_factory=factories.get("picpay"),
                permissoes_exigidas=_PERMISSOES_VERIFICACAO,
            )
            status_provedor = resultado.status_provedor
        elif provedor == "pagarme":
            resultado = verificar_checkout_pagarme_pdv(
                contexto=ctx,
                pagamento_id=pagamento_id,
                session_factory=session_factory,
                adapter_factory=factories.get("pagarme"),
                permissoes_exigidas=_PERMISSOES_VERIFICACAO,
            )
            status_provedor = resultado.status_provedor
        else:
            raise ErroCobrancaOnline("gateway_nao_suportado")
    except ErroCobrancaOnline:
        raise
    except Exception as exc:
        codigo = str(exc).strip()
        raise ErroCobrancaOnline(
            codigo if codigo and len(codigo) <= 80 else "verificacao_falhou"
        ) from exc

    status_cobranca = _status_cobranca_normalizado(status_provedor)
    if status_cobranca == "pendente" and expira_em:
        try:
            expira = datetime.fromisoformat(expira_em.replace("Z", "+00:00"))
            if expira.tzinfo is None:
                expira = expira.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > expira:
                status_cobranca = "expirado"
        except ValueError:
            pass

    with UnitOfWorkV1(session_factory) as uow:
        pagamento = uow.pagamentos.buscar_pagamento(
            contexto.tenant_id, contexto.unidade_id, pagamento_id
        )
        assert pagamento is not None
        pedido = uow.pedidos.buscar(
            pagamento.tenant_id,  # type: ignore[arg-type]
            pagamento.unidade_id,  # type: ignore[arg-type]
            pagamento.pedido_id,  # type: ignore[arg-type]
        )
        if pagamento.status is PagamentoStatus.PAGO:
            status_cobranca = "pago"
        return ResultadoVerificacaoCobranca(
            pagamento_id=pagamento.id,
            pedido_id=pedido_id,
            pedido_status=pedido.status.value if pedido else pedido_status,
            pagamento_status=pagamento.status.value,
            status_cobranca=status_cobranca,
            provedor=provedor,
        )


def _detalhes_obrigacao(
    *,
    metodo: MetodoPagamento,
    momento: MomentoPagamentoAtendimento,
    troco_para: Decimal | None,
    origem: str,
) -> tuple[tuple[str, str], ...]:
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
    detalhes: list[tuple[str, str]] = [
        ("momento_pagamento", momento.value),
        ("forma_rotulo", rotulos.get((metodo, momento), metodo.value)),
        ("origem_cobranca", origem),
    ]
    if troco_para is not None:
        detalhes.append(("troco_para", str(troco_para)))
    return tuple(detalhes)


def trocar_forma_pagamento(
    *,
    session_factory: SessionFactory,
    contexto: ContextoExecucao,
    pedido_id: str,
    pagamento_id_atual: str,
    metodo: MetodoPagamento,
    momento: MomentoPagamentoAtendimento,
    idempotency_key: str,
    troco_para: Decimal | None = None,
    pagador: PagadorAtendimento | None = None,
    origem: str = "atendente",
    secret_store: SecretStore | None = None,
    adapter_factories: dict[str, Any] | None = None,
) -> ResultadoTrocaFormaPagamento:
    """Troca a forma sem perder pedido/carrinho/endereço (D4).

    Só antes da cozinha (pedido aguardando confirmação) e sem valor pago.
    Cancela a obrigação antiga e cria outra para o mesmo pedido/valor;
    divergência de valor bloqueia a troca automática (conferência humana).
    """
    if not idempotency_key.strip():
        raise ErroCobrancaOnline("idempotency_key_obrigatoria")
    if momento is MomentoPagamentoAtendimento.AGORA and metodo not in {
        MetodoPagamento.PIX,
        MetodoPagamento.CARTAO_CREDITO,
    }:
        raise ErroCobrancaOnline("pagamento_agora_somente_pix_ou_cartao")
    if troco_para is not None and metodo is not MetodoPagamento.DINHEIRO:
        raise ErroCobrancaOnline("troco_somente_para_dinheiro")

    novo_pagamento_id = str(
        uuid5(
            NAMESPACE_URL,
            f"{contexto.tenant_id}:{contexto.unidade_id}:"
            f"{pagamento_id_atual}:troca:{idempotency_key}",
        )
    )
    agora = datetime.now(timezone.utc)
    ctx = contexto_cobranca_online(
        tenant_id=contexto.tenant_id,
        unidade_id=contexto.unidade_id,
        correlation_id=contexto.correlation_id,
        origem=origem,
    )
    provedor: str | None = None
    idempotente = False
    with UnitOfWorkV1(session_factory) as uow:
        assert uow.session is not None
        existente = uow.pagamentos.buscar_pagamento(
            contexto.tenant_id, contexto.unidade_id, novo_pagamento_id
        )
        if existente is not None:
            if existente.pedido_id != pedido_id or existente.metodo is not metodo:
                raise ErroCobrancaOnline("troca_idempotencia_divergente")
            idempotente = True
            pagamento_novo = existente
            pedido = uow.pedidos.buscar(
                existente.tenant_id,  # type: ignore[arg-type]
                existente.unidade_id,  # type: ignore[arg-type]
                existente.pedido_id,  # type: ignore[arg-type]
            )
            pedido_status = pedido.status.value if pedido else "desconhecido"
        else:
            atual = uow.pagamentos.buscar_pagamento(
                contexto.tenant_id, contexto.unidade_id, pagamento_id_atual
            )
            if atual is None or atual.pedido_id != pedido_id:
                raise ErroCobrancaOnline("pagamento_nao_encontrado")
            if atual.valor_pago.valor > 0 or atual.status in {
                PagamentoStatus.PAGO,
                PagamentoStatus.PARCIALMENTE_PAGO,
            }:
                raise ErroCobrancaOnline("pagamento_ja_liquidado")
            transacoes = uow.pagamentos.listar_transacoes(
                contexto.tenant_id, contexto.unidade_id, pagamento_id_atual
            )
            if any(
                dict(t.payload_resumo).get("divergencia_valor") == "1"
                for t in transacoes
            ):
                raise ErroCobrancaOnline(
                    "divergencia_exige_conferencia_humana"
                )
            pedido = uow.pedidos.buscar(
                atual.tenant_id,  # type: ignore[arg-type]
                atual.unidade_id,  # type: ignore[arg-type]
                atual.pedido_id,  # type: ignore[arg-type]
            )
            if pedido is None:
                raise ErroCobrancaOnline("pedido_nao_encontrado")
            if pedido.status is not PedidoStatus.AGUARDANDO_CONFIRMACAO:
                raise ErroCobrancaOnline("pedido_ja_em_preparo")
            pedido_status = pedido.status.value
            if momento is MomentoPagamentoAtendimento.AGORA:
                opcoes = resolver_opcoes_cobranca(
                    session=uow.session,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                )
                provedor = (
                    opcoes.pix_provedor
                    if metodo is MetodoPagamento.PIX
                    else opcoes.cartao_provedor
                )
                if provedor is None:
                    raise ErroCobrancaOnline("gateway_nao_homologado")
                if _pagador_exigido(provedor, metodo) and pagador is None:
                    raise ErroCobrancaOnline("dados_pagador_obrigatorios")
            if atual.status is not PagamentoStatus.CANCELADO:
                cancelado = cancelar_pagamento(
                    contexto=ctx,
                    repositorio=uow.pagamentos,
                    pagamento_id=atual.id,
                    motivo="troca_forma_pagamento_cliente",
                    idempotency_key=f"troca:{idempotency_key}:cancelar",
                    expected_version=atual.versao,
                    timestamp=agora,
                )
                if not cancelado.idempotente:
                    uow.registrar_efeitos(
                        eventos=cancelado.eventos,
                        auditorias=cancelado.auditorias,
                    )
            criado = criar_obrigacao_pagamento(
                contexto=ctx,
                repositorio=uow.pagamentos,
                pagamento_id=novo_pagamento_id,
                pedido_id=pedido_id,
                valor_previsto=atual.valor_previsto,
                metodo=metodo,
                idempotency_key=f"troca:{idempotency_key}:obrigacao",
                timestamp=agora,
                provedor=provedor,
                recebimento_posterior=(
                    momento is MomentoPagamentoAtendimento.NA_ENTREGA
                ),
                detalhes=_detalhes_obrigacao(
                    metodo=metodo,
                    momento=momento,
                    troco_para=troco_para,
                    origem=origem,
                ),
            )
            if not criado.idempotente:
                uow.registrar_efeitos(
                    eventos=criado.eventos, auditorias=criado.auditorias
                )
            pagamento_novo = criado.pagamento
            uow.commit()

    cobranca: CobrancaOnlineAtendimento | None = None
    cobranca_erro: str | None = None
    if momento is MomentoPagamentoAtendimento.AGORA:
        try:
            cobranca = iniciar_cobranca_online(
                session_factory=session_factory,
                contexto=contexto,
                pagamento_id=novo_pagamento_id,
                pagador=pagador,
                secret_store=secret_store,
                adapter_factories=adapter_factories,
            )
        except ErroCobrancaOnline as exc:
            cobranca_erro = str(exc)
    return ResultadoTrocaFormaPagamento(
        pedido_id=pedido_id,
        pedido_status=pedido_status,
        pagamento_id=novo_pagamento_id,
        pagamento_status=pagamento_novo.status.value,
        metodo=metodo,
        momento=momento,
        cobranca=cobranca,
        cobranca_erro=cobranca_erro,
        idempotente=idempotente,
    )


def detalhes_pagamento_pedido(
    *,
    session: Session,
    tenant_id: str,
    unidade_id: str,
    pedido_id: str,
) -> dict[str, Any] | None:
    """Forma/momento/troco do pagamento vigente, para Central/entregador."""
    from core.pagamentos.modelos_orm import (
        PagamentoORM,
        TransacaoPagamentoORM,
    )

    pagamentos = session.scalars(
        select(PagamentoORM)
        .where(
            PagamentoORM.tenant_id == tenant_id,
            PagamentoORM.unidade_id == unidade_id,
            PagamentoORM.pedido_id == pedido_id,
        )
        .order_by(PagamentoORM.criado_em.desc(), PagamentoORM.id.desc())
    ).all()
    if not pagamentos:
        return None
    vigente = next(
        (p for p in pagamentos if p.status != PagamentoStatus.CANCELADO.value),
        pagamentos[0],
    )
    iniciacao = session.scalar(
        select(TransacaoPagamentoORM)
        .where(
            TransacaoPagamentoORM.tenant_id == tenant_id,
            TransacaoPagamentoORM.unidade_id == unidade_id,
            TransacaoPagamentoORM.pagamento_id == vigente.id,
            TransacaoPagamentoORM.tipo == TipoTransacao.INICIACAO.value,
        )
        .order_by(TransacaoPagamentoORM.occurred_at.asc())
        .limit(1)
    )
    payload = dict(iniciacao.payload_resumo or {}) if iniciacao else {}
    divergente = session.scalar(
        select(TransacaoPagamentoORM.transacao_id)
        .where(
            TransacaoPagamentoORM.tenant_id == tenant_id,
            TransacaoPagamentoORM.unidade_id == unidade_id,
            TransacaoPagamentoORM.pagamento_id == vigente.id,
        )
        .limit(50)
    )
    tem_divergencia = False
    if divergente is not None:
        for transacao in session.scalars(
            select(TransacaoPagamentoORM).where(
                TransacaoPagamentoORM.tenant_id == tenant_id,
                TransacaoPagamentoORM.unidade_id == unidade_id,
                TransacaoPagamentoORM.pagamento_id == vigente.id,
            )
        ):
            if dict(transacao.payload_resumo or {}).get(
                "divergencia_valor"
            ) == "1":
                tem_divergencia = True
                break
    return {
        "pagamento_id": vigente.id,
        "status": vigente.status,
        "metodo": vigente.metodo,
        "provedor": vigente.provedor,
        "momento": payload.get("momento_pagamento"),
        "forma_rotulo": payload.get("forma_rotulo"),
        "troco_para": payload.get("troco_para"),
        "recebimento_posterior": bool(vigente.recebimento_posterior),
        "valor_previsto": str(Decimal(str(vigente.valor_previsto))),
        "valor_pago": str(Decimal(str(vigente.valor_pago))),
        "divergencia_valor": tem_divergencia,
    }


def linha_pagamento_na_entrega(
    detalhes: dict[str, Any] | None,
) -> str | None:
    """Linha sanitizada do ticket de cozinha para pagamento na entrega.

    Só existe para recebimento posterior ainda não baixado (dinheiro com
    troco ou maquininha). Pix/cartão online aguardando confirmação não
    gera linha — esse pedido nem é liberado para a cozinha. Sem contato,
    endereço ou dado do pagador: só método e troco.
    """
    if not detalhes:
        return None
    if detalhes.get("status") in {
        PagamentoStatus.PAGO.value,
        PagamentoStatus.CANCELADO.value,
    }:
        return None
    na_entrega = bool(detalhes.get("recebimento_posterior")) or (
        detalhes.get("momento")
        == MomentoPagamentoAtendimento.NA_ENTREGA.value
    )
    if not na_entrega:
        return None
    metodo = detalhes.get("metodo")
    if metodo == MetodoPagamento.DINHEIRO.value:
        descricao = "dinheiro"
        troco_raw = detalhes.get("troco_para")
        if troco_raw is not None:
            try:
                troco = Decimal(str(troco_raw)).quantize(Decimal("0.01"))
            except (ArithmeticError, ValueError):
                troco = None
            if troco is not None and troco > 0:
                valor = f"{troco:.2f}".replace(".", ",")
                descricao = f"dinheiro — troco para R$ {valor}"
    elif metodo == MetodoPagamento.CARTAO_CREDITO.value:
        descricao = "maquininha crédito"
    elif metodo == MetodoPagamento.CARTAO_DEBITO.value:
        descricao = "maquininha débito"
    else:
        descricao = "na entrega/retirada"
    return f"PAGAMENTO NA ENTREGA: {descricao}"


def resolver_pedido_por_vinculo_externo(
    *,
    session_factory: SessionFactory,
    provedor: str,
    id_externo: str,
) -> tuple[str, str, str, str] | None:
    """(tenant, unidade, pedido, correlation) pelo vínculo do ledger.

    Nunca confia em tenant/unidade do payload do webhook (D4).
    """
    if not id_externo.strip():
        return None
    with UnitOfWorkV1(session_factory) as uow:
        binding = uow.pagamentos.buscar_transacao_externa(
            provedor, id_externo, TipoTransacao.INICIACAO
        )
        if binding is None:
            return None
        pagamento = uow.pagamentos.buscar_pagamento(
            binding.tenant_id, binding.unidade_id, binding.pagamento_id
        )
        if pagamento is None:
            return None
        return (
            binding.tenant_id,
            binding.unidade_id,
            pagamento.pedido_id,
            binding.correlation_id,
        )
