"""Runtime comercial do canal WhatsApp para o Assistente de Atendimento V1.

O webhook só transporta entrada autenticada. Estado multi-turno é cifrado,
deduplicação usa Inbox persistente e efeitos comerciais continuam nos serviços
canônicos já existentes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from application.assistente_atendimento_runtime import (
    ResultadoRuntimeAssistente,
    RuntimeAssistenteAtendimentoV1,
    _contexto_agente,
)
from application.assistente_handoff_transacoes import HandoffAssistenteTransacionalV1
from application.kordena_cota_atendimento_ia import (
    DecisaoCotaAtendimentoIA,
    registrar_atendimento_ia,
)
from core.assistente_atendimento.atendimento_modelos import (
    CarrinhoAtendimento,
    CobrancaOnlineAtendimento,
    CotacaoEntregaAtendimento,
    EnderecoSugeridoAtendimento,
    EstadoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
    MomentoPagamentoAtendimento,
    PagadorAtendimento,
    PreferenciaPagamentoAtendimento,
    ResultadoAtendimento,
    ResultadoCheckoutAssistente,
    SugestaoProdutoAtendimento,
)
from core.assistente_atendimento.atendimento_servicos import (
    OPCAO_CARTAO_AGORA,
    OPCAO_DINHEIRO,
    OPCAO_MAQUININHA_CREDITO,
    OPCAO_MAQUININHA_DEBITO,
    OPCAO_NA_ENTREGA,
    OPCAO_PIX_AGORA,
    opcoes_pagamento_iniciais,
    opcoes_pagamento_na_entrega,
)
from core.assistente_atendimento.contexto import (
    ClienteAtendimento,
    ContextoAtendimento,
    TipoClienteAtendimento,
)
from core.assistente_atendimento.erros import (
    ErroAssistenteAtendimento,
    ErroEnderecoConfirmadoDivergente,
)
from core.delivery.erros import ErroDelivery
from core.dominio.enums import PagamentoStatus
from core.dominio.ids import (
    CorrelationId,
    EventoId,
    IdempotencyKey,
    TenantId,
    UnidadeId,
)
from core.entrega.modelos_orm import EntregaORM, EventoEntregaORM
from core.eventos.modelos import EnvelopeMensagem
from core.integracoes.google_maps import ErroGoogleMaps
from core.integracoes.provedores import (
    ErroProvedorExterno,
    MensagemWhatsAppEntrada,
    PortaWhatsAppAdapter,
)
from core.kds.modelos_orm import ProducaoItemORM
from core.pagamentos.modelos import MetodoPagamento
from core.pagamentos.modelos_orm import PagamentoORM
from core.pedidos.modelos_orm import PedidoORM
from core.seguranca.auditoria import EventoAuditoria
from core.seguranca.contexto import ContextoExecucao
from infra.assistente_atendimento.canal_estado_sqlalchemy import (
    EncryptedSQLAlchemyChannelStateStore,
)
from infra.assistente_atendimento.contexto_cliente_sqlalchemy import (
    ContextoClienteAtendimentoSQLAlchemy,
)
from infra.eventos.adaptador_sqlalchemy import RepositorioInboxSQLAlchemy
from infra.eventos.modelos_orm import InboxEventoORM
from infra.gerente_ia.persistencia_sqlalchemy import (
    RepositorioIdentidadeAssistenteSQLAlchemy,
)
from infra.seguranca.auditoria_sqlalchemy import RepositorioAuditoriaSQLAlchemy
from infra.transacoes.uow import UnitOfWorkV1

SessionFactory = Callable[[], Session]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SnapshotOperacionalAssistente:
    pedido_id: str
    pedido_status: str
    pagamento_id: str | None
    pagamento_status: str | None
    producao_status: tuple[str, ...]
    entrega_id: str | None
    entrega_status: str | None
    entrega_evento: str | None
    pagamento_forma: str | None = None
    pagamento_troco_para: str | None = None

    @property
    def fingerprint(self) -> str:
        payload = {
            "pedido_id": self.pedido_id,
            "pedido_status": self.pedido_status,
            "pagamento_id": self.pagamento_id,
            "pagamento_status": self.pagamento_status,
            "producao_status": self.producao_status,
            "entrega_id": self.entrega_id,
            "entrega_status": self.entrega_status,
            "entrega_evento": self.entrega_evento,
            "pagamento_forma": self.pagamento_forma,
            "pagamento_troco_para": self.pagamento_troco_para,
        }
        return hashlib.sha256(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class ResultadoMensagemCanal:
    mensagem_id: str
    duplicada: bool
    outbound_id: str | None
    estado: str | None
    handoff: bool = False


def _decimal(valor: object) -> Decimal:
    return Decimal(str(valor))


def _serializar_carrinho(carrinho: CarrinhoAtendimento | None):
    if carrinho is None:
        return None
    entrega = None
    if carrinho.entrega is not None:
        e = carrinho.entrega
        entrega = {
            "endereco_formatado": e.endereco_formatado,
            "cep": e.cep,
            "place_id": e.place_id,
            "numero": e.numero,
            "latitude": e.latitude,
            "longitude": e.longitude,
            "distancia_metros": e.distancia_metros,
            "eta_rota_minutos": e.eta_rota_minutos,
            "area_id": e.area_id,
            "nome_area": e.nome_area,
            "taxa": str(e.taxa),
            "sla_minutos": e.sla_minutos,
            "sla_maxutos": e.sla_maxutos,
            "versao_area": e.versao_area,
        }
    pagamento = None
    if carrinho.pagamento is not None:
        pagador = carrinho.pagamento.pagador
        pagamento = {
            "metodo": carrinho.pagamento.metodo.value,
            "momento": (
                carrinho.pagamento.momento.value
                if carrinho.pagamento.momento is not None
                else None
            ),
            "valor_para_troco": (
                str(carrinho.pagamento.valor_para_troco)
                if carrinho.pagamento.valor_para_troco is not None
                else None
            ),
            # Pagador só vive no estado cifrado do canal; nunca em
            # mensagem, auditoria ou log.
            "pagador": (
                {
                    "nome": pagador.nome,
                    "email": pagador.email,
                    "documento": pagador.documento,
                }
                if pagador is not None
                else None
            ),
        }
    return {
        "tenant_id": carrinho.tenant_id,
        "unidade_id": carrinho.unidade_id,
        "conversa_id": carrinho.conversa_id,
        "mensagem_id": carrinho.mensagem_id,
        "itens": [
            {
                "produto_id": item.produto_id,
                "nome_produto": item.nome_produto,
                "quantidade": item.quantidade,
                "preco_unitario": str(item.preco_unitario),
            }
            for item in carrinho.itens
        ],
        "fingerprint": carrinho.fingerprint,
        "modalidade": carrinho.modalidade.value,
        "endereco_solicitado": carrinho.endereco_solicitado,
        "endereco_cep_solicitado": carrinho.endereco_cep_solicitado,
        "endereco_numero_solicitado": carrinho.endereco_numero_solicitado,
        "endereco_sugerido": (
            {
                "tenant_id": carrinho.endereco_sugerido.tenant_id,
                "unidade_id": carrinho.endereco_sugerido.unidade_id,
                "cep": carrinho.endereco_sugerido.cep,
                "numero": carrinho.endereco_sugerido.numero,
                "logradouro": carrinho.endereco_sugerido.logradouro,
                "bairro": carrinho.endereco_sugerido.bairro,
                "cidade": carrinho.endereco_sugerido.cidade,
                "uf": carrinho.endereco_sugerido.uf,
                "endereco_formatado": (carrinho.endereco_sugerido.endereco_formatado),
                "place_id": carrinho.endereco_sugerido.place_id,
                "conversa_id": carrinho.endereco_sugerido.conversa_id,
                "carrinho_fingerprint": (
                    carrinho.endereco_sugerido.carrinho_fingerprint
                ),
                "versao": carrinho.endereco_sugerido.versao,
                "mensagem_proposta_id": (
                    carrinho.endereco_sugerido.mensagem_proposta_id
                ),
            }
            if carrinho.endereco_sugerido is not None
            else None
        ),
        "endereco_confirmado": carrinho.endereco_confirmado,
        "entrega": entrega,
        "pagamento": pagamento,
        "cliente_nome": carrinho.cliente_nome,
    }


def _desserializar_carrinho(payload) -> CarrinhoAtendimento | None:
    if payload is None:
        return None
    entrega_payload = payload.get("entrega")
    entrega = None
    if isinstance(entrega_payload, dict):
        entrega = CotacaoEntregaAtendimento(
            endereco_formatado=str(entrega_payload["endereco_formatado"]),
            cep=str(entrega_payload["cep"]),
            place_id=str(entrega_payload["place_id"]),
            numero=str(entrega_payload.get("numero") or ""),
            latitude=float(entrega_payload["latitude"]),
            longitude=float(entrega_payload["longitude"]),
            distancia_metros=int(entrega_payload["distancia_metros"]),
            eta_rota_minutos=int(entrega_payload["eta_rota_minutos"]),
            area_id=str(entrega_payload["area_id"]),
            nome_area=str(entrega_payload["nome_area"]),
            taxa=_decimal(entrega_payload["taxa"]),
            sla_minutos=int(entrega_payload["sla_minutos"]),
            sla_maxutos=int(entrega_payload["sla_maxutos"]),
            versao_area=int(entrega_payload["versao_area"]),
        )
    pagamento_payload = payload.get("pagamento")
    pagamento = None
    if isinstance(pagamento_payload, dict):
        troco = pagamento_payload.get("valor_para_troco")
        momento_bruto = pagamento_payload.get("momento")
        pagador_payload = pagamento_payload.get("pagador")
        pagador = None
        if isinstance(pagador_payload, dict):
            try:
                pagador = PagadorAtendimento(
                    nome=str(pagador_payload.get("nome") or ""),
                    email=str(pagador_payload.get("email") or ""),
                    documento=str(pagador_payload.get("documento") or ""),
                )
            except ValueError:
                pagador = None
        try:
            pagamento = PreferenciaPagamentoAtendimento(
                metodo=MetodoPagamento(str(pagamento_payload["metodo"])),
                valor_para_troco=_decimal(troco) if troco is not None else None,
                momento=(
                    MomentoPagamentoAtendimento(str(momento_bruto))
                    if momento_bruto
                    else None
                ),
                pagador=pagador,
            )
        except ValueError:
            pagamento = None
    sugerido_payload = payload.get("endereco_sugerido")
    endereco_sugerido = None
    if isinstance(sugerido_payload, dict):
        try:
            endereco_sugerido = EnderecoSugeridoAtendimento(
                tenant_id=str(sugerido_payload.get("tenant_id") or ""),
                unidade_id=str(sugerido_payload.get("unidade_id") or ""),
                cep=str(sugerido_payload.get("cep") or ""),
                numero=str(sugerido_payload.get("numero") or ""),
                logradouro=str(sugerido_payload.get("logradouro") or ""),
                bairro=str(sugerido_payload.get("bairro") or ""),
                cidade=str(sugerido_payload.get("cidade") or ""),
                uf=str(sugerido_payload.get("uf") or ""),
                endereco_formatado=str(
                    sugerido_payload.get("endereco_formatado") or ""
                ),
                place_id=str(sugerido_payload.get("place_id") or ""),
                conversa_id=str(sugerido_payload.get("conversa_id") or ""),
                carrinho_fingerprint=str(
                    sugerido_payload.get("carrinho_fingerprint") or ""
                ),
                versao=str(sugerido_payload.get("versao") or ""),
                mensagem_proposta_id=str(
                    sugerido_payload.get("mensagem_proposta_id") or ""
                ),
            )
            if endereco_sugerido.tenant_id != str(
                payload["tenant_id"]
            ) or endereco_sugerido.unidade_id != str(payload["unidade_id"]):
                endereco_sugerido = None
        except ValueError:
            endereco_sugerido = None
    cep_solicitado = payload.get("endereco_cep_solicitado")
    if cep_solicitado is not None and len(re.sub(r"\D", "", str(cep_solicitado))) != 8:
        cep_solicitado = None
    return CarrinhoAtendimento(
        tenant_id=str(payload["tenant_id"]),
        unidade_id=str(payload["unidade_id"]),
        conversa_id=str(payload["conversa_id"]),
        mensagem_id=str(payload["mensagem_id"]),
        itens=tuple(
            ItemCarrinhoAtendimento(
                produto_id=str(item["produto_id"]),
                nome_produto=str(item["nome_produto"]),
                quantidade=int(item["quantidade"]),
                preco_unitario=_decimal(item["preco_unitario"]),
            )
            for item in payload.get("itens", [])
            if isinstance(item, dict)
        ),
        fingerprint=str(payload["fingerprint"]),
        modalidade=ModalidadePedidoAtendimento(str(payload["modalidade"])),
        endereco_solicitado=(
            str(payload["endereco_solicitado"])
            if payload.get("endereco_solicitado") is not None
            else None
        ),
        entrega=entrega,
        pagamento=pagamento,
        endereco_cep_solicitado=(str(cep_solicitado) if cep_solicitado else None),
        endereco_numero_solicitado=(
            str(payload["endereco_numero_solicitado"])
            if payload.get("endereco_numero_solicitado")
            else None
        ),
        endereco_sugerido=endereco_sugerido,
        endereco_confirmado=bool(payload.get("endereco_confirmado", False)),
        cliente_nome=(
            str(payload["cliente_nome"]) if payload.get("cliente_nome") else None
        ),
    )


def _serializar_checkout(checkout: ResultadoCheckoutAssistente | None):
    if checkout is None:
        return None
    return {
        "pedido_id": checkout.pedido_id,
        "pedido_status": checkout.pedido_status,
        "pagamento_id": checkout.pagamento_id,
        "pagamento_status": (
            checkout.pagamento_status.value
            if checkout.pagamento_status is not None
            else None
        ),
        "metodo_pagamento": (
            checkout.metodo_pagamento.value
            if checkout.metodo_pagamento is not None
            else None
        ),
        "estoque_reservado": checkout.estoque_reservado,
        "estoque_idempotente": checkout.estoque_idempotente,
        "entrega_id": checkout.entrega_id,
        "entrega_status": checkout.entrega_status,
        "idempotente": checkout.idempotente,
        "cobranca": (
            {
                "provedor": checkout.cobranca.provedor,
                "status_provedor": checkout.cobranca.status_provedor,
                "pix_copia_cola": checkout.cobranca.pix_copia_cola,
                "qr_code_url": checkout.cobranca.qr_code_url,
                "qr_code_base64": checkout.cobranca.qr_code_base64,
                "pagamento_url": checkout.cobranca.pagamento_url,
                "expira_em": checkout.cobranca.expira_em,
                "idempotente": checkout.cobranca.idempotente,
            }
            if checkout.cobranca is not None
            else None
        ),
        "cobranca_erro": checkout.cobranca_erro,
    }


def _desserializar_checkout(payload) -> ResultadoCheckoutAssistente | None:
    if payload is None:
        return None
    return ResultadoCheckoutAssistente(
        pedido_id=str(payload["pedido_id"]),
        pedido_status=str(payload["pedido_status"]),
        pagamento_id=(
            str(payload["pagamento_id"]) if payload.get("pagamento_id") else None
        ),
        pagamento_status=(
            PagamentoStatus(str(payload["pagamento_status"]))
            if payload.get("pagamento_status")
            else None
        ),
        metodo_pagamento=(
            MetodoPagamento(str(payload["metodo_pagamento"]))
            if payload.get("metodo_pagamento")
            else None
        ),
        estoque_reservado=bool(payload.get("estoque_reservado", False)),
        estoque_idempotente=payload.get("estoque_idempotente"),
        entrega_id=str(payload["entrega_id"]) if payload.get("entrega_id") else None,
        entrega_status=(
            str(payload["entrega_status"]) if payload.get("entrega_status") else None
        ),
        idempotente=bool(payload.get("idempotente", False)),
        cobranca=(
            CobrancaOnlineAtendimento(
                provedor=str(payload["cobranca"].get("provedor") or ""),
                status_provedor=str(
                    payload["cobranca"].get("status_provedor") or "pendente"
                ),
                pix_copia_cola=payload["cobranca"].get("pix_copia_cola"),
                qr_code_url=payload["cobranca"].get("qr_code_url"),
                qr_code_base64=payload["cobranca"].get("qr_code_base64"),
                pagamento_url=payload["cobranca"].get("pagamento_url"),
                expira_em=payload["cobranca"].get("expira_em"),
                idempotente=bool(payload["cobranca"].get("idempotente", False)),
            )
            if isinstance(payload.get("cobranca"), dict)
            else None
        ),
        cobranca_erro=(
            str(payload["cobranca_erro"]) if payload.get("cobranca_erro") else None
        ),
    )


def _serializar_runtime(runtime: ResultadoRuntimeAssistente) -> dict[str, object]:
    resultado = runtime.resultado
    return {
        "cliente_tipo": runtime.contexto.cliente.tipo.value,
        "cliente_ref": runtime.contexto.cliente.cliente_ref,
        "cliente_nome": runtime.contexto.cliente.nome,
        "resultado": {
            "estado": resultado.estado.value,
            "mensagem": resultado.mensagem,
            "carrinho": _serializar_carrinho(resultado.carrinho),
            "checkout": _serializar_checkout(resultado.checkout),
            "handoff_motivo": resultado.handoff_motivo,
            "sugestao": (
                {
                    "produto_id": resultado.sugestao.produto_id,
                    "nome": resultado.sugestao.nome,
                    "preco": str(resultado.sugestao.preco),
                    "tipo": resultado.sugestao.tipo,
                    "substitui_produto_id": resultado.sugestao.substitui_produto_id,
                }
                if resultado.sugestao is not None
                else None
            ),
            "auditoria": list(resultado.auditoria),
        },
    }


def _runtime_inicial_sem_ia(
    *,
    contexto: ContextoExecucao,
    conversa_id: str,
    mensagem: str,
) -> ResultadoRuntimeAssistente:
    """Estado mínimo para passar a conversa a uma pessoa sem chamar a IA."""

    return ResultadoRuntimeAssistente(
        contexto=ContextoAtendimento(
            contexto_execucao=_contexto_agente(contexto),
            conversa_id=conversa_id,
            canal="whatsapp",
            cliente=ClienteAtendimento(
                tipo=TipoClienteAtendimento.NOVO,
                cliente_ref=None,
            ),
        ),
        resultado=ResultadoAtendimento(
            estado=EstadoAtendimento.HANDOFF_HUMANO,
            mensagem=mensagem,
        ),
    )


def _restaurar_runtime(
    *,
    payload: dict[str, object],
    contexto_solicitante: ContextoExecucao,
    conversa_id: str,
    session: Session,
) -> ResultadoRuntimeAssistente:
    cliente = ClienteAtendimento(
        tipo=TipoClienteAtendimento(str(payload["cliente_tipo"])),
        cliente_ref=(
            str(payload["cliente_ref"]) if payload.get("cliente_ref") else None
        ),
        nome=str(payload["cliente_nome"]) if payload.get("cliente_nome") else None,
    )
    contexto_execucao = _contexto_agente(contexto_solicitante)
    customer_context = None
    if cliente.cliente_ref is not None:
        customer_context = ContextoClienteAtendimentoSQLAlchemy(session).resolver(
            contexto=contexto_execucao,
            cliente_ref=cliente.cliente_ref,
        )
    contexto = ContextoAtendimento(
        contexto_execucao=contexto_execucao,
        conversa_id=conversa_id,
        canal="whatsapp",
        cliente=cliente,
        customer_context=customer_context,
    )
    resultado_payload = payload.get("resultado")
    if not isinstance(resultado_payload, dict):
        raise TypeError("estado_canal_sem_resultado")
    resultado = ResultadoAtendimento(
        estado=EstadoAtendimento(str(resultado_payload["estado"])),
        mensagem=str(resultado_payload["mensagem"]),
        carrinho=_desserializar_carrinho(resultado_payload.get("carrinho")),
        checkout=_desserializar_checkout(resultado_payload.get("checkout")),
        handoff_motivo=(
            str(resultado_payload["handoff_motivo"])
            if resultado_payload.get("handoff_motivo")
            else None
        ),
        sugestao=(
            SugestaoProdutoAtendimento(
                produto_id=str(resultado_payload["sugestao"]["produto_id"]),
                nome=str(resultado_payload["sugestao"]["nome"]),
                preco=Decimal(str(resultado_payload["sugestao"]["preco"])),
                tipo=str(resultado_payload["sugestao"].get("tipo", "cross_sell")),
                substitui_produto_id=(
                    str(resultado_payload["sugestao"]["substitui_produto_id"])
                    if resultado_payload["sugestao"].get("substitui_produto_id")
                    else None
                ),
            )
            if isinstance(resultado_payload.get("sugestao"), dict)
            else None
        ),
        auditoria=tuple(
            (str(item[0]), str(item[1]))
            for item in resultado_payload.get("auditoria", [])
            if isinstance(item, (list, tuple)) and len(item) == 2
        ),
    )
    return ResultadoRuntimeAssistente(contexto=contexto, resultado=resultado)


def _afirmativo(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().strip().split())
    return normalizado in {
        "sim",
        "confirmo",
        "confirmado",
        "pode confirmar",
        "pode seguir",
        "continuar",
        "pode continuar",
    }


def _pede_humano(texto: str) -> bool:
    normalizado = texto.casefold()
    return any(
        termo in normalizado
        for termo in ("atendente", "humano", "reclamação", "reclamacao")
    )


def _modalidade(texto: str) -> ModalidadePedidoAtendimento | None:
    normalizado = texto.casefold()
    entrega = "entrega" in normalizado or "delivery" in normalizado
    retirada = "retirada" in normalizado or "retirar" in normalizado
    if entrega == retirada:
        return None
    return (
        ModalidadePedidoAtendimento.ENTREGA
        if entrega
        else ModalidadePedidoAtendimento.RETIRADA
    )


def _troco_para(texto: str) -> Decimal | None:
    match = re.search(
        r"troco(?:\s+para)?\s+(?:r\$\s*)?(\d+(?:[.,]\d{1,2})?)",
        texto.casefold(),
    )
    if match is None:
        return None
    return Decimal(match.group(1).replace(",", "."))


def _opcoes_pagamento_auditoria(
    runtime: ResultadoRuntimeAssistente,
) -> list[str]:
    bruto = next(
        (
            valor
            for chave, valor in reversed(runtime.resultado.auditoria)
            if chave == "opcoes_pagamento"
        ),
        None,
    )
    if not bruto:
        return []
    return [chave for chave in bruto.split(",") if chave]


def _escolha_pagamento_texto(
    texto: str,
) -> tuple[MetodoPagamento, MomentoPagamentoAtendimento] | str | None:
    """Texto livre -> (método, momento), "na_entrega" ou None (D4).

    "Pix" é Pix agora; "cartão agora/link" é cartão agora; crédito/débito
    sem "agora" é maquininha na entrega/retirada; dinheiro é na entrega.
    """
    normalizado = " ".join(texto.casefold().strip().split())
    agora = MomentoPagamentoAtendimento.AGORA
    na_entrega = MomentoPagamentoAtendimento.NA_ENTREGA
    if "pix" in normalizado:
        return (MetodoPagamento.PIX, agora)
    if any(
        termo in normalizado
        for termo in (
            "cartão agora",
            "cartao agora",
            "pagar pelo link",
            "link de pagamento",
            "link seguro",
            "pagar online",
            "pagar agora",
        )
    ):
        return (MetodoPagamento.CARTAO_CREDITO, agora)
    if "maquininha" in normalizado or "maquininha" in normalizado:
        if "débito" in normalizado or "debito" in normalizado:
            return (MetodoPagamento.CARTAO_DEBITO, na_entrega)
        return (MetodoPagamento.CARTAO_CREDITO, na_entrega)
    if "dinheiro" in normalizado or _troco_para(texto) is not None:
        return (MetodoPagamento.DINHEIRO, na_entrega)
    if "débito" in normalizado or "debito" in normalizado:
        return (MetodoPagamento.CARTAO_DEBITO, na_entrega)
    if "crédito" in normalizado or "credito" in normalizado:
        return (MetodoPagamento.CARTAO_CREDITO, na_entrega)
    if any(
        termo in normalizado
        for termo in (
            "na entrega",
            "na retirada",
            "pagar na entrega",
            "pago na entrega",
            "pagamento na entrega",
            "quando chegar",
            "na hora da entrega",
        )
    ):
        return OPCAO_NA_ENTREGA
    if "cartão" in normalizado or "cartao" in normalizado:
        return (MetodoPagamento.CARTAO_CREDITO, na_entrega)
    return None


def _parse_pagador(
    texto: str, *, nome_conhecido: str | None = None
) -> PagadorAtendimento | None:
    """Nome + e-mail + CPF/CNPJ do texto; nunca ecoa os dados de volta."""
    email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", texto)
    documento_match = re.search(
        r"(?<!\d)(\d{3}\.?\d{3}\.?\d{3}-?\d{2}|"
        r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2})(?!\d)",
        texto,
    )
    if email_match is None or documento_match is None:
        return None
    resto = texto.replace(email_match.group(0), " ").replace(
        documento_match.group(0), " "
    )
    resto = re.sub(
        r"(?i)\b(nome|cpf|cnpj|e-?mail|documento)\b\s*:?",
        " ",
        resto,
    )
    nome = " ".join(
        parte.strip(" ,;:-")
        for parte in re.split(r"[,;\n]", resto)
        if len(parte.strip(" ,;:-")) >= 2
    ).strip()
    if len(nome.split()) < 2 and nome_conhecido:
        nome = nome_conhecido
    try:
        return PagadorAtendimento(
            nome=nome,
            email=email_match.group(0),
            documento=documento_match.group(0),
        )
    except ValueError:
        return None


def _pede_tentar_novo(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().strip().split())
    return any(
        termo in normalizado
        for termo in (
            "tentar de novo",
            "tenta de novo",
            "gerar de novo",
            "nova cobrança",
            "nova cobranca",
            "reenvia",
            "manda de novo",
            "outra cobrança",
            "outra cobranca",
        )
    )


def _ja_paguei(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().strip().split())
    return any(
        termo in normalizado
        for termo in (
            "já paguei",
            "ja paguei",
            "paguei",
            "pagamento feito",
            "fiz o pix",
            "pix feito",
            "comprovante",
        )
    )


def _ceps_distintos(texto: str) -> tuple[str, ...]:
    """CEPs válidos distintos na mensagem, na ordem em que aparecem."""
    vistos: list[str] = []
    for inicio, fim in re.findall(r"(?<!\d)(\d{5})[-\s]?(\d{3})(?!\d)", texto):
        cep = f"{inicio}{fim}"
        if cep not in vistos:
            vistos.append(cep)
    return tuple(vistos)


def _cep(texto: str) -> str | None:
    # Dois CEPs distintos = ambíguo: nunca escolher o primeiro (P2
    # Codex na PR #288 — cotava para o lugar errado). O mesmo CEP
    # repetido não é ambiguidade.
    distintos = _ceps_distintos(texto)
    if len(distintos) != 1:
        return None
    return distintos[0]


def _versao_sugestao_endereco(sugestao, *, conversa_id: str, fingerprint: str) -> str:
    bruto = (
        f"{sugestao.tenant_id}|{sugestao.unidade_id}|{conversa_id}|"
        f"{fingerprint}|{sugestao.cep}|{sugestao.numero.casefold()}|"
        f"{sugestao.place_id}"
    )
    return hashlib.sha256(bruto.encode("utf-8")).hexdigest()


def _normalizar_texto_curto(texto: str) -> str:
    return " ".join(texto.casefold().strip().strip(".!").split())


def _confirma_endereco(texto: str) -> bool:
    normalizado = _normalizar_texto_curto(texto)
    return normalizado in {
        "sim",
        "sim confirmar",
        "sim, confirmar",
        "confirmo",
        "confirmado",
        "pode confirmar",
        "é esse mesmo",
        "e esse mesmo",
        "é esse",
        "e esse",
        "está correto",
        "esta correto",
        "correto",
        "pode seguir",
        "pode continuar",
        "continuar",
    }


def _recusa_endereco(texto: str) -> bool:
    normalizado = _normalizar_texto_curto(texto)
    return normalizado in {
        "não",
        "nao",
        "não corrigir",
        "nao corrigir",
        "não, corrigir",
        "nao, corrigir",
        "corrigir",
        "está errado",
        "esta errado",
        "não é esse",
        "nao e esse",
        "outro endereço",
        "outro endereco",
    }


def _numero_imovel(texto: str, *, cep: str | None = None) -> str | None:
    """Extrai número do imóvel sem confundir CEP nem opção de lista."""
    limpo = texto.strip()
    sem_cep = limpo
    if cep:
        sem_cep = re.sub(
            rf"(?<!\d){cep[:5]}[-\s]?{cep[5:]}(?!\d)",
            " ",
            sem_cep,
        )
    else:
        sem_cep = re.sub(r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)", " ", sem_cep)
    no_numero = re.search(
        r"(?i)\b(?:é|eh|fica)?\s*no\s+(\d{1,6}[A-Za-z]?)(?!\d)",
        sem_cep,
    )
    if no_numero is None:
        no_numero = re.search(
            r"(?i)\b(?:na verdade|corrigindo|corrige(?:\s+para)?|"
            r"o certo é|certo é)\s*(?:é|eh|para)?\s*"
            r"(\d{1,6}[A-Za-z]?)(?!\d)",
            sem_cep,
        )
    if no_numero:
        return no_numero.group(1).upper()
    explicito = re.search(
        r"(?i)\b(?:n[uú]mero|nro|num|n[º°.]?)\s*(?:é|eh|[:#-])?\s*"
        r"(\d{1,6}[A-Za-z]?)(?!\d)",
        sem_cep,
    )
    if explicito:
        return explicito.group(1).upper()
    # CEP + número puro, ou número puro como resposta nesta etapa.
    puro = re.fullmatch(r"[\s,;:-]*(\d{1,6}[A-Za-z]?)[\s,;:.!-]*", sem_cep)
    if puro:
        return puro.group(1).upper()
    # Endereço completo: primeiro número inequívoco após vírgula,
    # desde que não seja o CEP removido acima.
    completo = re.search(
        r"(?:rua|avenida|av\.|alameda|travessa|estrada|rodovia|praça|"
        r"praca|largo|via)\b[^,;\n]*[,;]\s*(\d{1,6}[A-Za-z]?)(?!\d)",
        sem_cep,
        flags=re.IGNORECASE,
    )
    if completo:
        return completo.group(1).upper()
    rua_numero = re.search(
        r"(?:rua|avenida|av\.|alameda|travessa|estrada|rodovia|praça|"
        r"praca|largo|via)\b[^,;\n]*?\s(\d{1,6}[A-Za-z]?)(?=\s*[,;]|\s*$)",
        sem_cep,
        flags=re.IGNORECASE,
    )
    if rua_numero:
        return rua_numero.group(1).upper()
    return None


_FRASES_META_ENDERECO = (
    "não sei",
    "nao sei",
    "puxa pelo cep",
    "puxa o cep",
    "pelo cep",
    "enviar o cep",
    "envio o cep",
    "mandar o cep",
    "mando o cep",
    "nome da rua",
    "qual é a rua",
    "qual e a rua",
    "qual é o bairro",
    "qual e o bairro",
)


def _frase_meta_endereco(texto: str) -> bool:
    """Frase sobre o endereço (não o endereço em si).

    "Não sei o nome da rua, puxa pelo CEP" contém a palavra "rua",
    mas não é logradouro: aceitar como rua poluía o estado e a
    atendente passava a perguntar o bairro em loop (prova 16/12/2026).
    """
    normalizado = " ".join(texto.casefold().split())
    return any(frase in normalizado for frase in _FRASES_META_ENDERECO)


def _rua_informada(texto: str) -> str | None:
    """Rua dita pelo cliente como correção/ajuda, sem CEP/número.

    Só aceita logradouro de verdade: tipo (rua/avenida/...) no início
    do trecho (com prefixo curto opcional "é na"/"fica na"/"moro na")
    seguido do nome. Frase do cliente mencionando "rua" não vira rua.
    """
    if _frase_meta_endereco(texto):
        return None
    sem_cep = re.sub(r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)", " ", texto)
    sem_numero = re.sub(
        r"(?i)\b(?:n[uú]mero|nro|num|n[º°.]?)\s*(?:é|eh|[:#-])?\s*"
        r"\d{1,6}[A-Za-z]?(?!\d)",
        " ",
        sem_cep,
    )
    candidato = " ".join(sem_numero.strip(" ,;:-").split())
    match = re.search(
        r"(?i)(?:^|[,;]\s*|\b(?:na|no)\s+)(?:é\s+|eh\s+|fica\s+|moro\s+)?"
        r"(?:na\s+|no\s+|a\s+|o\s+)?"
        r"(rua|avenida|av\.|alameda|travessa|estrada|rodovia|"
        r"praça|praca|largo|via)\b\s*(.+)$",
        candidato,
    )
    if match is None:
        return None
    nome = match.group(2).strip(" ,;:-")
    # Nome de logradouro: curto, sem verbos de frase nem pergunta.
    if (
        len(nome) < 2
        or len(nome.split()) > 8
        or "?" in nome
        or re.search(
            r"(?i)\b(não|nao|sei|puxa|envia|enviar|manda|mandar|cep|"
            r"quero|vou|preciso|qual)\b",
            nome,
        )
    ):
        return None
    return f"{match.group(1)} {nome}".strip()


def _estado_conversa_expirado(
    estado: EstadoAtendimento,
    atualizado_em: datetime | None,
    agora: datetime,
) -> bool:
    """Estado de pedido em andamento parado há 2h+ não retoma.

    Sem isso, uma saudação horas depois caía no meio da coleta de
    endereço antiga (CEP/número/rua parciais) em vez de começar um
    atendimento novo. Checkout registrado e pagamento online pendente
    não expiram aqui (pedido/pagamento reais em curso); handoff tem
    regra própria de reabertura preservando o carrinho.
    """
    if atualizado_em is None or estado in {
        EstadoAtendimento.CHECKOUT_REGISTRADO,
        EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
        EstadoAtendimento.HANDOFF_HUMANO,
    }:
        return False
    if atualizado_em.tzinfo is None:
        atualizado_em = atualizado_em.replace(tzinfo=timezone.utc)
    return agora - atualizado_em >= timedelta(hours=2)


def _tentativa_cep(texto: str) -> str | None:
    """Sequência de dígitos que parece tentativa de CEP (7–11 dígitos).

    CEP válido tem 8; 9 dígitos (transcrição real 16/12/2026:
    "123456789") não casa em _cep e, sem explicação, a atendente
    repetia "Só falta o CEP" em loop. Nunca truncar/adivinhar qual
    dígito sobra — quem corrige é o cliente.
    """
    for sequencia in re.findall(r"(?<!\d)\d(?:[\s-]?\d)+(?!\d)", texto):
        digitos = re.sub(r"\D", "", sequencia)
        if 7 <= len(digitos) <= 11:
            return digitos
    return None


def _cep_malformado(texto: str) -> str | None:
    """Tentativa de CEP com tamanho errado, sem CEP válido na mensagem.

    Quando existe, ela nunca pode ser mascarada por CEP pendente ou
    pela sugestão anterior: o cliente tentou corrigir o CEP, então a
    atendente avisa e pede o CEP certo antes de qualquer consulta.
    """
    if _cep(texto) is not None:
        return None
    tentativa = _tentativa_cep(texto)
    if tentativa is not None and len(tentativa) != 8:
        return tentativa
    return None


def _mensagem_cep_malformado(tentativa: str) -> str:
    return (
        f"Esse CEP veio com {len(tentativa)} dígitos — o CEP "
        "tem 8 dígitos, no formato 00000-000. Confere e me "
        "manda o CEP de novo?"
    )


def _mensagem_snapshot(snapshot: SnapshotOperacionalAssistente) -> str:
    rotulos = {
        "criado": "recebido pela loja",
        "aceito": "aceito pela loja",
        "confirmado": "confirmado",
        "aguardando_confirmacao": "aguardando confirmação da loja",
        "enviado_producao": "na cozinha",
        "em_preparo": "em preparo na cozinha",
        "pronto": "pronto",
        "saiu_para_entrega": "saiu para entrega",
        "entregue": "entregue",
        "cancelado": "cancelado",
        "aguardando_pagamento": "aguardando confirmação do pagamento",
        "pendente": "aguardando confirmação do pagamento",
        "aguardando_entrega": "a pagar na entrega/retirada",
        "pago": "pagamento confirmado",
    }

    def rotulo(valor: str) -> str:
        return rotulos.get(valor, valor.replace("_", " "))

    # Verdade na conversa: "pagamento confirmado/cozinha" só com pago.
    if snapshot.pagamento_status == "pago" and snapshot.pedido_status in {
        "confirmado",
        "enviado_producao",
        "em_preparo",
        "pronto",
        "saiu_para_entrega",
        "entregue",
    }:
        partes = [
            (
                "Pagamento confirmado ✅ Seu pedido está "
                f"{rotulo(snapshot.pedido_status)}."
            )
        ]
    elif snapshot.pagamento_status == "pendente" and (
        snapshot.pedido_status == "aguardando_confirmacao"
    ):
        partes = [
            (
                "Seu pedido está aguardando a confirmação do pagamento. "
                "Assim que o banco confirmar, ele entra na cozinha e eu "
                "te aviso por aqui."
            )
        ]
    else:
        partes = [f"Seu pedido está {rotulo(snapshot.pedido_status)}."]
        if snapshot.pagamento_status is not None:
            detalhe_forma = (
                f" ({snapshot.pagamento_forma})" if snapshot.pagamento_forma else ""
            )
            troco = (
                f", troco para R$ {Decimal(snapshot.pagamento_troco_para):.2f}"
                if snapshot.pagamento_troco_para
                else ""
            )
            partes.append(
                f"Pagamento: {rotulo(snapshot.pagamento_status)}{detalhe_forma}{troco}."
            )
    if snapshot.entrega_status is not None:
        partes.append(f"Entrega: {rotulo(snapshot.entrega_status)}.")
    if snapshot.pedido_status not in {"entregue", "cancelado"}:
        # Status canônico, sem ETA inventado: prazo só com fonte operacional.
        partes.append(
            "Não vou estimar prazo novo sem uma fonte operacional que o confirme."
        )
    partes.append("Quer fazer um novo pedido? É só me dizer o que você quer.")
    return " ".join(partes)


def _pede_status(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().split())
    return any(
        f in normalizado
        for f in (
            "cadê meu pedido",
            "cade meu pedido",
            "onde está meu pedido",
            "onde esta meu pedido",
            "status do pedido",
            "meu pedido já",
            "meu pedido ja",
            "já saiu",
            "ja saiu",
        )
    )


def _numero_escolha(texto: str) -> int | None:
    """Resposta só com número (ex.: "1", "opção 2") para listas numeradas."""
    normalizado = " ".join(texto.casefold().strip().split())
    match = re.fullmatch(
        r"(?:op[cç][aã]o\s+|n[uú]mero\s+|item\s+)?(\d{1,2})\s*[.)]?",
        normalizado,
    )
    return int(match.group(1)) if match else None


def _opcoes_numeradas(runtime: ResultadoRuntimeAssistente) -> list[list[str]]:
    bruto = next(
        (
            valor
            for chave, valor in runtime.resultado.auditoria
            if chave == "opcoes_numeradas"
        ),
        None,
    )
    if not bruto:
        return []
    try:
        opcoes = json.loads(bruto)
    except (json.JSONDecodeError, TypeError):
        return []
    return [
        [str(opcao[0]), str(opcao[1])]
        for opcao in opcoes
        if isinstance(opcao, (list, tuple)) and len(opcao) == 2
    ]


def _tentativas(runtime: ResultadoRuntimeAssistente, chave: str) -> int:
    valor = next((v for k, v in runtime.resultado.auditoria if k == chave), "0")
    try:
        return int(valor)
    except (TypeError, ValueError):
        return 0


def _com_tentativa(
    runtime: ResultadoRuntimeAssistente, chave: str, mensagem: str
) -> ResultadoRuntimeAssistente:
    auditoria = tuple((k, v) for k, v in runtime.resultado.auditoria if k != chave) + (
        (chave, str(_tentativas(runtime, chave) + 1)),
    )
    return ResultadoRuntimeAssistente(
        contexto=runtime.contexto,
        resultado=replace(runtime.resultado, mensagem=mensagem, auditoria=auditoria),
    )


_TERMOS_ENDERECO = (
    "rua ",
    "avenida",
    "av.",
    "av ",
    "estrada",
    "travessa",
    "alameda",
    "rodovia",
    "praça",
    "praca",
)


def _extrair_dados(texto: str) -> dict[str, object]:
    """Dados úteis informados em qualquer estado (não descartar)."""
    modalidade = _modalidade(texto)
    endereco = None
    # P2 (16/12/2026): CEP isolado não é endereço — não pode substituir
    # o endereço já guardado na cotação. Só vira endereço texto com
    # termo de endereço (rua/avenida/...) ou conteúdo além do CEP.
    sem_cep = re.sub(r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)", " ", texto)
    tem_conteudo = len(re.findall(r"[A-Za-zÀ-ÿ]{2,}", sem_cep)) >= 2
    if not _frase_meta_endereco(texto) and (
        _rua_informada(texto) is not None
        or (_cep(texto) is not None and tem_conteudo)
    ):
        endereco = texto.strip()
        if modalidade is None:
            modalidade = ModalidadePedidoAtendimento.ENTREGA
    escolha = _escolha_pagamento_texto(texto)
    pagamento = None
    momento = None
    if isinstance(escolha, tuple):
        pagamento, momento = escolha
    return {
        "modalidade": modalidade,
        "endereco_texto": endereco,
        "pagamento": pagamento,
        "momento_pagamento": momento,
        "troco_para": _troco_para(texto),
    }


def _tem_dado_util(dados: dict[str, object]) -> bool:
    return any(
        dados.get(chave) is not None
        for chave in ("modalidade", "endereco_texto", "pagamento")
    )


@dataclass(frozen=True)
class _OrigemEnvioResposta:
    """Identidade do estado que originou uma resposta ao provedor.

    O retorno (sucesso ou erro) pode chegar depois de o cliente já ter
    corrigido o pedido e um estado mais novo ter sido salvo. Só grava no
    estado da conversa se esta origem ainda for a vigente.
    """

    conversa_id: str
    mensagem_entrada_id: str
    versao_estado: int
    proposta: tuple[str, ...] | None
    ultimo_outbound_id: str | None


def _identidade_proposta_runtime(
    runtime: ResultadoRuntimeAssistente,
) -> tuple[str, ...] | None:
    carrinho = runtime.resultado.carrinho
    if carrinho is None or carrinho.endereco_sugerido is None:
        return None
    sugestao = carrinho.endereco_sugerido
    return (
        sugestao.conversa_id,
        sugestao.place_id,
        sugestao.versao,
        sugestao.carrinho_fingerprint,
        sugestao.mensagem_proposta_id,
    )


def _identidade_proposta_persistida(
    state: dict[str, object] | None,
) -> tuple[str, ...] | None:
    if not isinstance(state, dict):
        return None
    resultado = state.get("resultado")
    if not isinstance(resultado, dict):
        return None
    carrinho = resultado.get("carrinho")
    if not isinstance(carrinho, dict):
        return None
    sugestao = carrinho.get("endereco_sugerido")
    if not isinstance(sugestao, dict):
        return None
    return tuple(
        str(sugestao.get(campo) or "")
        for campo in (
            "conversa_id",
            "place_id",
            "versao",
            "carrinho_fingerprint",
            "mensagem_proposta_id",
        )
    )


class RuntimeCanalWhatsAppV1:
    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        runtime: RuntimeAssistenteAtendimentoV1 | None = None,
        handoff: HandoffAssistenteTransacionalV1 | None = None,
        link_cardapio_resolver: Callable[[str, str], str | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._runtime = runtime or RuntimeAssistenteAtendimentoV1(session_factory)
        self._handoff = handoff or HandoffAssistenteTransacionalV1(session_factory)
        self._link_cardapio_resolver = link_cardapio_resolver

    def _link_cardapio_publico(self, *, tenant_id: str, unidade_id: str) -> str | None:
        """Link do cardápio público da unidade, só se publicado.

        Nunca inventa link: sem publicação ativa (ou sem public_id),
        retorna None e a saudação segue só com o chat numerado.
        """
        if self._link_cardapio_resolver is not None:
            try:
                return self._link_cardapio_resolver(tenant_id, unidade_id)
            except Exception:
                logger.exception("falha ao resolver link do cardápio público")
                return None
        try:
            from application.cardapio_publico import consultar_publicacao

            db = self._session_factory()
            try:
                publicacao = consultar_publicacao(
                    session=db, tenant_id=tenant_id, unidade_id=unidade_id
                )
            finally:
                db.close()
        except Exception:
            logger.exception("falha ao consultar publicação do cardápio")
            return None
        if (
            publicacao is None
            or not publicacao.publicada
            or not publicacao.public_id.strip()
        ):
            return None
        base = (
            os.getenv("FM_AI_PUBLIC_WEB_BASE_URL", "").strip().rstrip("/")
            or "https://app.kordenaia.com.br"
        )
        if not base.startswith("https://"):
            return None
        slug = publicacao.slug.strip()
        caminho = f"/cardapio/{publicacao.public_id}"
        if slug:
            caminho = f"{caminho}/{slug}"
        return f"{base}{caminho}"

    def _com_link_na_saudacao(
        self,
        runtime: ResultadoRuntimeAssistente,
        *,
        tenant_id: str,
        unidade_id: str,
    ) -> ResultadoRuntimeAssistente:
        """Saudação/acolhimento com link + chat numerado como fallback."""
        if (
            runtime.resultado.estado
            is not EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
            or not runtime.resultado.mensagem.strip()
            or "/cardapio/" in runtime.resultado.mensagem
        ):
            return runtime
        link = self._link_cardapio_publico(tenant_id=tenant_id, unidade_id=unidade_id)
        if not link:
            return runtime
        mensagem = (
            f"{runtime.resultado.mensagem}\n\n"
            "Se preferir, peça pelo nosso cardápio digital, é rápido: "
            f"{link}\n"
            "Ou continue por aqui mesmo, respondendo com o número ou o "
            "nome do item. Para falar com uma pessoa, digite *atendente*."
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime.contexto,
            resultado=replace(
                runtime.resultado,
                mensagem=mensagem,
                auditoria=(
                    *runtime.resultado.auditoria,
                    ("link_cardapio", "enviado_na_saudacao"),
                ),
            ),
        )

    def _contexto(
        self,
        *,
        tenant_id: str,
        unidade_id: str,
        mensagem_id: str,
    ) -> ContextoExecucao:
        return ContextoExecucao.sistema(
            identidade="meta-whatsapp-ingress-v1",
            motivo="webhook WhatsApp autenticado para atendimento",
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            correlation_id=f"wa:{mensagem_id}",
            solicitado_em=datetime.now(timezone.utc),
        )

    def _nome_publico(self, session: Session, contexto: ContextoExecucao) -> str:
        identidade = RepositorioIdentidadeAssistenteSQLAlchemy(session).obter(
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
        )
        return (
            identidade.nome_publico
            if identidade is not None
            else "Assistente de Atendimento"
        )

    def consultar_status(
        self,
        *,
        session: Session,
        contexto: ContextoExecucao,
        pedido_id: str,
        pagamento_id: str | None = None,
    ) -> SnapshotOperacionalAssistente:
        pedido = session.scalar(
            select(PedidoORM).where(
                PedidoORM.tenant_id == contexto.tenant_id,
                PedidoORM.unidade_id == contexto.unidade_id,
                PedidoORM.id == pedido_id,
            )
        )
        if pedido is None:
            raise LookupError("pedido_indisponivel_no_escopo")
        pagamento = None
        if pagamento_id is not None:
            pagamento = session.scalar(
                select(PagamentoORM).where(
                    PagamentoORM.tenant_id == contexto.tenant_id,
                    PagamentoORM.unidade_id == contexto.unidade_id,
                    PagamentoORM.id == pagamento_id,
                    PagamentoORM.pedido_id == pedido_id,
                )
            )
        if pagamento is None:
            pagamento = session.scalar(
                select(PagamentoORM)
                .where(
                    PagamentoORM.tenant_id == contexto.tenant_id,
                    PagamentoORM.unidade_id == contexto.unidade_id,
                    PagamentoORM.pedido_id == pedido_id,
                )
                .order_by(PagamentoORM.atualizado_em.desc())
                .limit(1)
            )
        producao = tuple(
            sorted(
                {
                    str(status)
                    for status in session.scalars(
                        select(ProducaoItemORM.status).where(
                            ProducaoItemORM.tenant_id == contexto.tenant_id,
                            ProducaoItemORM.unidade_id == contexto.unidade_id,
                            ProducaoItemORM.pedido_id == pedido_id,
                        )
                    ).all()
                }
            )
        )
        entrega = session.scalar(
            select(EntregaORM).where(
                EntregaORM.tenant_id == contexto.tenant_id,
                EntregaORM.unidade_id == contexto.unidade_id,
                EntregaORM.pedido_id == pedido_id,
            )
        )
        evento_entrega = None
        if entrega is not None:
            evento_entrega = session.scalar(
                select(EventoEntregaORM.tipo)
                .where(
                    EventoEntregaORM.tenant_id == contexto.tenant_id,
                    EventoEntregaORM.unidade_id == contexto.unidade_id,
                    EventoEntregaORM.entrega_id == entrega.id,
                )
                .order_by(
                    EventoEntregaORM.ocorrido_em.desc(),
                    EventoEntregaORM.event_id.desc(),
                )
                .limit(1)
            )
        forma = None
        troco_para = None
        try:
            from application.cobranca_online import detalhes_pagamento_pedido

            detalhes = detalhes_pagamento_pedido(
                session=session,
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                pedido_id=pedido_id,
            )
            if detalhes is not None:
                forma = detalhes.get("forma_rotulo")
                troco_para = detalhes.get("troco_para")
        except Exception:  # noqa: BLE001 - snapshot segue sem detalhe
            forma = None
            troco_para = None
        return SnapshotOperacionalAssistente(
            pedido_id=pedido_id,
            pedido_status=str(pedido.status),
            pagamento_id=str(pagamento.id) if pagamento is not None else None,
            pagamento_status=(str(pagamento.status) if pagamento is not None else None),
            pagamento_forma=forma,
            pagamento_troco_para=troco_para,
            producao_status=producao,
            entrega_id=str(entrega.id) if entrega is not None else None,
            entrega_status=str(entrega.status) if entrega is not None else None,
            entrega_evento=str(evento_entrega) if evento_entrega else None,
        )

    def notificar_status_pedido(
        self,
        *,
        contexto: ContextoExecucao,
        pedido_id: str,
        adapter: PortaWhatsAppAdapter,
    ) -> int:
        """Envia snapshot somente quando o estado operacional realmente mudou."""

        if not pedido_id.strip():
            raise ValueError("pedido_id_obrigatorio")
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            store = EncryptedSQLAlchemyChannelStateStore(db)
            estados = store.obter_por_pedido(
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                pedido_id=pedido_id,
            )
            enviados = 0
            for estado in estados:
                snapshot = self.consultar_status(
                    session=db,
                    contexto=contexto,
                    pedido_id=pedido_id,
                    pagamento_id=estado.pagamento_id,
                )
                fingerprint = snapshot.fingerprint
                if fingerprint == estado.ultimo_status_hash:
                    continue
                try:
                    outbound_id = adapter.enviar_whatsapp(
                        destinatario=estado.recipient,
                        texto=_mensagem_snapshot(snapshot),
                        idempotency_key=(f"status:{pedido_id}:{fingerprint[:24]}"),
                    )
                except ErroProvedorExterno:
                    # POST Meta pode ter sido aceito antes de um timeout. Não repetir
                    # automaticamente evita mensagem duplicada; o próximo inbound
                    # consulta as fontes canônicas novamente.
                    store.salvar(
                        contexto=contexto,
                        canal="whatsapp",
                        recipient=estado.recipient,
                        conversa_id=estado.conversa_id,
                        estado=estado.estado,
                        state=estado.state,
                        pedido_id=estado.pedido_id,
                        pagamento_id=estado.pagamento_id,
                        entrega_id=estado.entrega_id,
                        ultimo_inbound_id=estado.ultimo_inbound_id,
                        ultimo_outbound_id=estado.ultimo_outbound_id,
                        ultimo_status_hash=fingerprint,
                        versao_esperada=estado.versao,
                    )
                    continue
                store.salvar(
                    contexto=contexto,
                    canal="whatsapp",
                    recipient=estado.recipient,
                    conversa_id=estado.conversa_id,
                    estado=estado.estado,
                    state=estado.state,
                    pedido_id=estado.pedido_id,
                    pagamento_id=estado.pagamento_id,
                    entrega_id=estado.entrega_id,
                    ultimo_inbound_id=estado.ultimo_inbound_id,
                    ultimo_outbound_id=outbound_id,
                    ultimo_status_hash=fingerprint,
                    versao_esperada=estado.versao,
                )
                enviados += 1
            uow.commit()
            return enviados
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()

    def _registrar_cota_ia(
        self,
        *,
        tenant_id: str,
        unidade_id: str,
        sender_hash: str,
        mensagem_id: str,
    ) -> DecisaoCotaAtendimentoIA:
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            decisao = registrar_atendimento_ia(
                db,
                tenant_id=tenant_id,
                unidade_id=unidade_id,
                sender_hash=sender_hash,
                mensagem_id=mensagem_id,
                agora=datetime.now(timezone.utc),
            )
            uow.commit()
            return decisao
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()

    def _handoff_resultado(
        self,
        *,
        runtime: ResultadoRuntimeAssistente,
        motivo: str,
        mensagem_contexto: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        checkout = runtime.resultado.checkout
        metadata: dict[str, str | int | bool] = {
            "estado": runtime.resultado.estado.value,
            "pedido_id": checkout.pedido_id if checkout is not None else "nao_criado",
        }
        self._handoff.registrar(
            contexto=runtime.contexto.contexto_execucao,
            conversa_id=runtime.contexto.conversa_id,
            motivo=motivo,
            metadata_segura=metadata,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime.contexto,
            resultado=ResultadoAtendimento(
                estado=EstadoAtendimento.HANDOFF_HUMANO,
                mensagem=(
                    (f"{mensagem_contexto} " if mensagem_contexto is not None else "")
                    + "Encaminhei este atendimento para uma pessoa da "
                    "equipe, que continua daqui sem você precisar repetir "
                    "nada."
                ),
                carrinho=runtime.resultado.carrinho,
                checkout=runtime.resultado.checkout,
                handoff_motivo=motivo,
                auditoria=(*runtime.resultado.auditoria, ("handoff", motivo)),
            ),
        )

    def _aplicar_extraidos(
        self, runtime: ResultadoRuntimeAssistente, texto: str
    ) -> tuple[ResultadoRuntimeAssistente, dict[str, object]]:
        dados = _extrair_dados(texto)
        if (
            _tem_dado_util(dados)
            and runtime.resultado.carrinho is not None
            and hasattr(self._runtime, "aplicar_dados_coletados")
        ):
            runtime = self._runtime.aplicar_dados_coletados(
                runtime_anterior=runtime,
                modalidade=dados["modalidade"],
                endereco_texto=dados["endereco_texto"],
                pagamento=dados["pagamento"],
                troco_para=dados["troco_para"],
                momento_pagamento=dados.get("momento_pagamento"),
            )
        return runtime, dados

    def _consultar_endereco_canal(
        self,
        runtime: ResultadoRuntimeAssistente,
        *,
        cep: str,
        numero: str,
        endereco_texto: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        carrinho = runtime.resultado.carrinho
        if carrinho is None:
            return runtime
        base = ResultadoRuntimeAssistente(
            contexto=runtime.contexto,
            resultado=replace(
                runtime.resultado,
                estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                carrinho=replace(
                    carrinho,
                    endereco_solicitado=endereco_texto,
                    endereco_cep_solicitado=cep,
                    endereco_numero_solicitado=numero,
                    endereco_sugerido=None,
                    endereco_confirmado=False,
                    entrega=None,
                ),
                auditoria=tuple(
                    (k, v)
                    for k, v in runtime.resultado.auditoria
                    if k
                    not in {
                        "cep_anotado",
                        "cep_ambiguo",
                        "endereco_salvo_ofertado",
                    }
                ),
            ),
        )
        try:
            sugestao = self._runtime.consultar_endereco_entrega(
                runtime_anterior=base,
                cep=cep,
                numero=numero,
                endereco_texto=endereco_texto,
            )
            contexto = runtime.contexto.contexto_execucao
            if (
                sugestao.tenant_id != contexto.tenant_id
                or sugestao.unidade_id != contexto.unidade_id
                or sugestao.cep != cep
                or sugestao.numero.casefold() != numero.casefold()
            ):
                raise ErroAssistenteAtendimento("endereco_maps_ambiguo")
        except (
            ErroDelivery,
            ErroAssistenteAtendimento,
            LookupError,
            ValueError,
        ) as exc:
            codigo = getattr(exc, "codigo", None) or str(exc)
            # Anti-loop: mesma consulta (CEP+número+variante) falhando
            # repetida não repete a mesma pergunta. Na 2ª falha pede
            # rua+bairro/conferir CEP; na 3ª escala para humano com o
            # contexto preservado, em vez de loop infinito.
            variante = (
                " ".join(endereco_texto.casefold().split())
                if endereco_texto
                else "sem_rua"
            )
            chave_falha = f"{cep}|{numero.casefold()}|{variante}"
            falhas = 1
            anterior = dict(base.resultado.auditoria).get(
                "consulta_endereco_falhas", ""
            )
            if anterior.rpartition(":")[0] == chave_falha:
                try:
                    falhas = int(anterior.rpartition(":")[2]) + 1
                except ValueError:
                    falhas = 1
            auditoria_falha = tuple(
                (k, v)
                for k, v in base.resultado.auditoria
                if k != "consulta_endereco_falhas"
            ) + (
                ("consulta_endereco", codigo or "erro"),
                ("consulta_endereco_falhas", f"{chave_falha}:{falhas}"),
            )
            if falhas >= 3:
                return self._handoff_resultado(
                    runtime=ResultadoRuntimeAssistente(
                        contexto=base.contexto,
                        resultado=replace(
                            base.resultado, auditoria=auditoria_falha
                        ),
                    ),
                    motivo="endereco_nao_localizado_apos_tentativas",
                    mensagem_contexto=(
                        "Não consegui localizar esse endereço pelo CEP "
                        "e número informados."
                    ),
                )
            if falhas == 2:
                mensagem = (
                    "Ainda não localizei pelo CEP e número. Me passa a "
                    "rua e o bairro numa mensagem só, ou confere se o "
                    "CEP e o número estão certos."
                )
            elif endereco_texto and _rua_informada(endereco_texto):
                mensagem = "Já tenho o CEP, o número e a rua. Qual é o bairro?"
            else:
                mensagem = "Já tenho o CEP e o número. Qual é a rua?"
            return ResultadoRuntimeAssistente(
                contexto=base.contexto,
                resultado=replace(
                    base.resultado,
                    mensagem=mensagem,
                    auditoria=auditoria_falha,
                ),
            )
        carrinho_base = base.resultado.carrinho
        assert carrinho_base is not None
        sugestao = replace(
            sugestao,
            conversa_id=base.contexto.conversa_id,
            carrinho_fingerprint=carrinho_base.fingerprint,
            versao=_versao_sugestao_endereco(
                sugestao,
                conversa_id=base.contexto.conversa_id,
                fingerprint=carrinho_base.fingerprint,
            ),
        )
        return ResultadoRuntimeAssistente(
            contexto=base.contexto,
            resultado=replace(
                base.resultado,
                estado=(EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA),
                mensagem=(
                    f"Encontrei: {sugestao.rotulo_confirmacao}. "
                    "É esse o endereço de entrega?\n"
                    "1. Sim, confirmar\n"
                    "2. Não, corrigir"
                ),
                carrinho=replace(
                    carrinho_base,
                    endereco_solicitado=endereco_texto,
                    endereco_sugerido=sugestao,
                    endereco_confirmado=False,
                ),
                auditoria=tuple(
                    (k, v)
                    for k, v in base.resultado.auditoria
                    if k != "consulta_endereco_falhas"
                )
                + (("consulta_endereco", "sugestao_unica"),),
            ),
        )

    def _cotar_endereco_confirmado(
        self,
        runtime: ResultadoRuntimeAssistente,
        sugestao: EnderecoSugeridoAtendimento,
    ) -> ResultadoRuntimeAssistente:
        carrinho = runtime.resultado.carrinho
        if carrinho is None:
            return runtime
        endereco_texto = (
            f"{sugestao.endereco_formatado} CEP {sugestao.cep}"
            if sugestao.cep not in re.sub(r"\D", "", sugestao.endereco_formatado)
            else sugestao.endereco_formatado
        )
        confirmado = ResultadoRuntimeAssistente(
            contexto=runtime.contexto,
            resultado=replace(
                runtime.resultado,
                estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                carrinho=replace(
                    carrinho,
                    endereco_solicitado=endereco_texto,
                    endereco_cep_solicitado=sugestao.cep,
                    endereco_numero_solicitado=sugestao.numero,
                    endereco_sugerido=None,
                    endereco_confirmado=True,
                ),
                auditoria=tuple(
                    (k, v)
                    for k, v in runtime.resultado.auditoria
                    if k != "endereco_salvo_ofertado"
                )
                + (("confirmacao_endereco", "confirmado"),),
            ),
        )
        try:
            return self._runtime.cotar_entrega(
                runtime_anterior=confirmado,
                endereco_texto=endereco_texto,
                cep=sugestao.cep,
                place_id_confirmado=sugestao.place_id,
                numero_confirmado=sugestao.numero,
            )
        except ErroEnderecoConfirmadoDivergente as exc:
            # Maps devolveu outro imóvel (B) com mesmo CEP/número.
            # Aceite era do imóvel A: apresentar B e pedir novo aceite,
            # sem cotar, salvar validado ou avançar para pagamento.
            nova = exc.sugestao
            contexto = runtime.contexto.contexto_execucao
            if (
                nova.tenant_id != contexto.tenant_id
                or nova.unidade_id != contexto.unidade_id
                or nova.cep != sugestao.cep
                or nova.numero.casefold() != sugestao.numero.casefold()
                or nova.place_id == sugestao.place_id
            ):
                nova = None
            if nova is None:
                return ResultadoRuntimeAssistente(
                    contexto=confirmado.contexto,
                    resultado=replace(
                        confirmado.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=(
                            "Não consegui validar esse endereço agora. "
                            "Já tenho o CEP e o número. Qual é a rua?"
                        ),
                        carrinho=replace(
                            carrinho,
                            endereco_solicitado=None,
                            entrega=None,
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                        ),
                        auditoria=(
                            *confirmado.resultado.auditoria,
                            ("cotacao_entrega", exc.codigo),
                        ),
                    ),
                )
            nova = replace(
                nova,
                conversa_id=runtime.contexto.conversa_id,
                carrinho_fingerprint=carrinho.fingerprint,
                versao=_versao_sugestao_endereco(
                    nova,
                    conversa_id=runtime.contexto.conversa_id,
                    fingerprint=carrinho.fingerprint,
                ),
                mensagem_proposta_id="",
            )
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    estado=(
                        EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
                    ),
                    mensagem=(
                        "Conferi de novo e encontrei outro endereço para "
                        f"esse CEP e número: {nova.rotulo_confirmacao}. "
                        "É esse o endereço de entrega?\n"
                        "1. Sim, confirmar\n"
                        "2. Não, corrigir"
                    ),
                    carrinho=replace(
                        carrinho,
                        endereco_solicitado=None,
                        endereco_cep_solicitado=nova.cep,
                        endereco_numero_solicitado=nova.numero,
                        endereco_sugerido=nova,
                        endereco_confirmado=False,
                        entrega=None,
                    ),
                    auditoria=(
                        *runtime.resultado.auditoria,
                        ("confirmacao_endereco", "place_id_divergente"),
                    ),
                ),
            )
        except (
            ErroDelivery,
            ErroAssistenteAtendimento,
            ErroGoogleMaps,
            LookupError,
            ValueError,
        ) as exc:
            # ErroGoogleMaps não pode virar silêncio na confirmação.
            codigo = getattr(exc, "codigo", None) or str(exc)
            carrinho_conf = confirmado.resultado.carrinho
            assert carrinho_conf is not None
            if codigo == "cliente_novo_exige_cadastro_antes_da_cotacao":
                return ResultadoRuntimeAssistente(
                    contexto=confirmado.contexto,
                    resultado=replace(
                        confirmado.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE,
                        mensagem=(
                            "Anotei o endereço. Para concluir, posso "
                            "registrar seu contato nesta loja? Responda "
                            "sim para continuar ou peça um atendente."
                        ),
                        auditoria=(
                            *confirmado.resultado.auditoria,
                            ("cotacao_entrega", codigo),
                        ),
                    ),
                )
            if codigo in {
                "fora_da_area_de_entrega",
                "fora_do_alcance_entrega",
            }:
                return ResultadoRuntimeAssistente(
                    contexto=confirmado.contexto,
                    resultado=replace(
                        confirmado.resultado,
                        estado=(EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA),
                        mensagem=(
                            "Esse endereço fica fora da nossa área de "
                            "entrega. Você prefere:\n"
                            "1. Retirada na loja\n"
                            "2. Informar outro endereço\n"
                            "Responda com o número ou o nome da opção."
                        ),
                        carrinho=replace(
                            carrinho_conf,
                            modalidade=(ModalidadePedidoAtendimento.INDEFINIDA),
                            endereco_solicitado=None,
                            entrega=None,
                            endereco_cep_solicitado=None,
                            endereco_numero_solicitado=None,
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                        ),
                        auditoria=(
                            *confirmado.resultado.auditoria,
                            ("cotacao_entrega", codigo),
                        ),
                    ),
                )
            return ResultadoRuntimeAssistente(
                contexto=confirmado.contexto,
                resultado=replace(
                    confirmado.resultado,
                    estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                    mensagem=(
                        "Não consegui validar esse endereço agora. "
                        "Já tenho o CEP e o número. Qual é a rua?"
                    ),
                    carrinho=replace(
                        carrinho_conf,
                        endereco_solicitado=None,
                        entrega=None,
                        endereco_sugerido=None,
                        endereco_confirmado=False,
                    ),
                    auditoria=(
                        *confirmado.resultado.auditoria,
                        ("cotacao_entrega", codigo or "erro"),
                    ),
                ),
            )

    def _avancar(
        self,
        *,
        runtime: ResultadoRuntimeAssistente,
        texto: str,
        recipient: str,
        mensagem_id: str,
        nome_publico: str = "atendente virtual",
        contexto_solicitante: ContextoExecucao | None = None,
        mensagem_citada_id: str | None = None,
        texto_citado: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        estado = runtime.resultado.estado
        if estado is EstadoAtendimento.HANDOFF_HUMANO:
            # Humano assumiu: silêncio. Nunca repetir a transferência.
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(runtime.resultado, mensagem=""),
            )
        if _pede_status(texto) and estado is not (
            EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE
        ):
            checkout = runtime.resultado.checkout
            if checkout is None:
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        mensagem=(
                            "Ainda não tenho um pedido confirmado nesta conversa. "
                            + runtime.resultado.mensagem
                        ),
                    ),
                )
            db = self._session_factory()
            try:
                snapshot = self.consultar_status(
                    session=db,
                    contexto=runtime.contexto.contexto_execucao,
                    pedido_id=checkout.pedido_id,
                    pagamento_id=checkout.pagamento_id,
                )
            finally:
                db.close()
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado, mensagem=_mensagem_snapshot(snapshot)
                ),
            )
        if estado is EstadoAtendimento.CHECKOUT_REGISTRADO and not _pede_humano(texto):
            # Pedido novo na mesma conversa: recomeça sem reperguntar cadastro.
            return self._runtime.interpretar_texto(
                contexto_solicitante=contexto_solicitante
                or runtime.contexto.contexto_execucao,
                conversa_id=runtime.contexto.conversa_id,
                mensagem_id=mensagem_id,
                identificador_cliente=recipient,
                mensagem=texto,
                nome_publico=nome_publico,
            )
        if _pede_humano(texto):
            if estado is EstadoAtendimento.CHECKOUT_REGISTRADO:
                checkout = runtime.resultado.checkout
                if checkout is not None:
                    db = self._session_factory()
                    try:
                        snapshot = self.consultar_status(
                            session=db,
                            contexto=runtime.contexto.contexto_execucao,
                            pedido_id=checkout.pedido_id,
                            pagamento_id=checkout.pagamento_id,
                        )
                    finally:
                        db.close()
                    runtime = ResultadoRuntimeAssistente(
                        contexto=runtime.contexto,
                        resultado=replace(
                            runtime.resultado,
                            mensagem=_mensagem_snapshot(snapshot),
                        ),
                    )
            return self._handoff_resultado(
                runtime=runtime,
                motivo="cliente_solicitou_atendimento_humano",
                mensagem_contexto=runtime.resultado.mensagem,
            )

        if estado is EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO:
            pendente = next(
                (
                    valor
                    for chave, valor in runtime.resultado.auditoria
                    if chave == "pedido_pendente"
                ),
                None,
            )
            opcoes = _opcoes_numeradas(runtime)
            numero = _numero_escolha(texto)
            if numero is not None and opcoes:
                if not 1 <= numero <= len(opcoes):
                    if _tentativas(runtime, "tentativas_escolha") >= 1:
                        return self._handoff_resultado(
                            runtime=runtime,
                            motivo="produto_nao_resolvido_apos_esclarecimento",
                        )
                    lista = "\n".join(
                        f"{i}. {nome} | R$ {Decimal(preco):.2f}"
                        for i, (nome, preco) in enumerate(opcoes, start=1)
                    )
                    return _com_tentativa(
                        runtime,
                        "tentativas_escolha",
                        "Não achei esse número nas opções. "
                        f"Escolha uma destas:\n{lista}\n"
                        "Responda com o número da opção ou o nome.",
                    )
                texto_escolha = f"quero {opcoes[numero - 1][0]}"
            else:
                texto_escolha = texto
            mensagem = (
                f"Pedido em andamento: {pendente}. "
                f"O cliente respondeu ao esclarecimento: {texto_escolha}"
                if pendente
                else texto_escolha
            )
            contexto_conversa = (
                f"Estado: aguardando escolha do item. "
                f"Cliente: {runtime.contexto.cliente.tipo.value}. "
                + (f"Pedido pendente: {pendente}. " if pendente else "")
                + (
                    "Opções apresentadas: "
                    + "; ".join(
                        f"{i}. {nome}"
                        for i, (nome, _preco) in enumerate(opcoes, start=1)
                    )
                    + ". "
                    if opcoes
                    else ""
                )
                + f"Última pergunta feita: {runtime.resultado.mensagem}"
            )
            novo = self._runtime.interpretar_texto(
                contexto_solicitante=contexto_solicitante
                or runtime.contexto.contexto_execucao,
                conversa_id=runtime.contexto.conversa_id,
                mensagem_id=mensagem_id,
                identificador_cliente=recipient,
                mensagem=mensagem,
                nome_publico=nome_publico,
                contexto_conversa=contexto_conversa,
            )
            anterior = dict(runtime.resultado.auditoria).get("esclarecimento")
            atual = dict(novo.resultado.auditoria).get("esclarecimento")
            if anterior in {"produto_ambiguo", "produto_nao_encontrado"} and atual in {
                "produto_ambiguo",
                "produto_nao_encontrado",
            }:
                return self._handoff_resultado(
                    runtime=novo,
                    motivo="produto_nao_resolvido_apos_esclarecimento",
                )
            return novo

        if estado is EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA:
            resposta = " ".join(re.sub(r"[,.!?]+", " ", texto.casefold()).split())
            if resposta in {
                "não",
                "nao",
                "não obrigado",
                "nao obrigado",
                "dispenso",
                "sem adicional",
                "sem complementos",
                "pode seguir sem",
                "não quero",
                "nao quero",
                "só isso",
                "so isso",
                "apenas isso",
                "pode seguir",
                "pode continuar",
                "quero finalizar",
                "sem mais nada",
            }:
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime,
                    aceitar=False,
                )
            if resposta in {
                "sim",
                "sim por favor",
                "pode adicionar",
                "adiciona",
                "quero sim",
                "aceito",
                "pode incluir",
                "inclua",
                "pode colocar",
                "sim coloca",
                "sim quero",
                "coloca",
            }:
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime,
                    aceitar=True,
                )
            # Cliente seguiu com dados do pedido: aproveitar e não insistir
            # na oferta (recusa implícita), sem perder o que foi informado.
            runtime, dados = self._aplicar_extraidos(runtime, texto)
            if _tem_dado_util(dados):
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime,
                    aceitar=False,
                )
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    mensagem="Você aceita a oferta sugerida? Responda sim ou não.",
                ),
            )

        if estado is EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE:
            runtime, dados = self._aplicar_extraidos(runtime, texto)
            if _afirmativo(texto):
                return self._runtime.registrar_cliente_minimo(
                    runtime_anterior=runtime,
                    identificador_cliente=recipient,
                )
            carrinho = runtime.resultado.carrinho
            anotado = ""
            if carrinho is not None and (
                carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
                or carrinho.endereco_solicitado
            ):
                anotado = "Anotei os dados que você passou. "
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    mensagem=(
                        anotado + "Para concluir, posso registrar seu contato "
                        "nesta loja? Responda sim para continuar ou peça "
                        "um atendente."
                    ),
                ),
            )

        if estado is EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA:
            # P1: não gravar a modalidade pela extração antes de
            # definir_modalidade — quem grava e avança é ele. Os demais
            # dados ditos junto ("entrega, pix") continuam aproveitados.
            dados = _extrair_dados(texto)
            if (
                _tem_dado_util({**dados, "modalidade": None})
                and runtime.resultado.carrinho is not None
                and hasattr(self._runtime, "aplicar_dados_coletados")
            ):
                runtime = self._runtime.aplicar_dados_coletados(
                    runtime_anterior=runtime,
                    modalidade=None,
                    endereco_texto=dados["endereco_texto"],
                    pagamento=dados["pagamento"],
                    troco_para=dados["troco_para"],
                    momento_pagamento=dados.get("momento_pagamento"),
                )
            modalidade = _modalidade(texto)
            numero = _numero_escolha(texto)
            if modalidade is None and numero in {1, 2}:
                modalidade = (
                    ModalidadePedidoAtendimento.RETIRADA
                    if numero == 1
                    else ModalidadePedidoAtendimento.ENTREGA
                )
            carrinho = runtime.resultado.carrinho
            if modalidade is None and carrinho is not None:
                modalidade = (
                    carrinho.modalidade
                    if carrinho.modalidade is not ModalidadePedidoAtendimento.INDEFINIDA
                    else None
                )
            if modalidade is None:
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        mensagem=(
                            "Você prefere:\n1. Retirada\n2. Entrega\n"
                            "Responda com o número ou o nome da opção."
                        ),
                    ),
                )
            definido = self._runtime.definir_modalidade(
                runtime_anterior=runtime,
                modalidade=modalidade,
            )
            # Endereço dito junto ("entrega na rua X") só é guardado
            # depois que a modalidade existe no carrinho.
            if (
                dados["endereco_texto"]
                and definido.resultado.carrinho is not None
                and hasattr(self._runtime, "aplicar_dados_coletados")
            ):
                definido = self._runtime.aplicar_dados_coletados(
                    runtime_anterior=definido,
                    modalidade=None,
                    endereco_texto=dados["endereco_texto"],
                    pagamento=dados["pagamento"],
                    troco_para=dados["troco_para"],
                    momento_pagamento=dados.get("momento_pagamento"),
                )
            cc = definido.contexto.customer_context
            carrinho_def = definido.resultado.carrinho
            if (
                modalidade is ModalidadePedidoAtendimento.ENTREGA
                and cc is not None
                and cc.possui_endereco_salvo
                and carrinho_def is not None
                and not carrinho_def.endereco_solicitado
                and carrinho_def.entrega is None
            ):
                definido = ResultadoRuntimeAssistente(
                    contexto=definido.contexto,
                    resultado=replace(
                        definido.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=(
                            "Entrega no seu endereço salvo?\n"
                            "1. Sim, usar o endereço salvo\n"
                            "2. Outro endereço (me passa o CEP e o número do imóvel)"
                        ),
                        auditoria=(
                            *definido.resultado.auditoria,
                            ("endereco_salvo_ofertado", "1"),
                        ),
                    ),
                )
            return definido

        if estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA:
            carrinho = runtime.resultado.carrinho
            sugestao = carrinho.endereco_sugerido if carrinho else None
            contexto = runtime.contexto.contexto_execucao
            if (
                carrinho is None
                or sugestao is None
                or sugestao.tenant_id != contexto.tenant_id
                or sugestao.unidade_id != contexto.unidade_id
                or carrinho.tenant_id != contexto.tenant_id
                or carrinho.unidade_id != contexto.unidade_id
                or sugestao.conversa_id != runtime.contexto.conversa_id
                or sugestao.carrinho_fingerprint != carrinho.fingerprint
                or sugestao.versao
                != _versao_sugestao_endereco(
                    sugestao,
                    conversa_id=runtime.contexto.conversa_id,
                    fingerprint=carrinho.fingerprint,
                )
            ):
                carrinho_limpo = (
                    replace(
                        carrinho,
                        endereco_sugerido=None,
                        endereco_confirmado=False,
                    )
                    if carrinho is not None
                    else None
                )
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=("Para entrega, me passa o CEP e o número do imóvel."),
                        carrinho=carrinho_limpo,
                        auditoria=tuple(
                            (k, v)
                            for k, v in runtime.resultado.auditoria
                            if k != "endereco_salvo_ofertado"
                        ),
                    ),
                )
            if _confirma_endereco(texto) or _numero_escolha(texto) == 1:
                def _id_canonico(valor: str | None) -> str:
                    limpo = (valor or "").strip()
                    return limpo.removeprefix("evo:")

                citacao_antiga = bool(
                    (
                        mensagem_citada_id
                        and _id_canonico(mensagem_citada_id)
                        != _id_canonico(sugestao.mensagem_proposta_id)
                    )
                    or (
                        texto_citado
                        and sugestao.rotulo_confirmacao.casefold()
                        not in texto_citado.casefold()
                    )
                )
                if citacao_antiga:
                    # "Sim" citando proposta anterior (A) não confirma
                    # a proposta corrigida atual (B): reapresentar B.
                    return ResultadoRuntimeAssistente(
                        contexto=runtime.contexto,
                        resultado=replace(
                            runtime.resultado,
                            mensagem=(
                                "Esse aceite era do endereço anterior. "
                                f"O endereço atual é: {sugestao.rotulo_confirmacao}. "
                                "É esse o endereço de entrega?\n"
                                "1. Sim, confirmar\n"
                                "2. Não, corrigir"
                            ),
                            auditoria=(
                                *runtime.resultado.auditoria,
                                ("confirmacao_endereco", "citacao_antiga"),
                            ),
                        ),
                    )
                return self._cotar_endereco_confirmado(runtime, sugestao)
            ceps_correcao = _ceps_distintos(texto)
            if len(ceps_correcao) > 1:
                formatados = " e ".join(f"{cep[:5]}-{cep[5:]}" for cep in ceps_correcao)
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=(
                            f"Você me passou dois CEPs: {formatados}. "
                            "Qual é o CEP certo do endereço de entrega?"
                        ),
                        carrinho=replace(
                            carrinho,
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                        ),
                        auditoria=(
                            *runtime.resultado.auditoria,
                            ("cep_ambiguo", ",".join(ceps_correcao)),
                        ),
                    ),
                )
            cep_correcao = _cep(texto)
            numero_correcao = _numero_imovel(texto, cep=cep_correcao or sugestao.cep)
            rua_correcao = _rua_informada(texto)
            # "2" é a opção Não, corrigir — nunca número do imóvel.
            if _numero_escolha(texto) == 2:
                numero_correcao = None
            tentativa_malformada = _cep_malformado(texto)
            if tentativa_malformada is not None:
                # Correção com CEP malformado nunca reusa o CEP da
                # sugestão anterior em silêncio: avisa antes de
                # consultar e descarta a sugestão que seria corrigida.
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=_mensagem_cep_malformado(tentativa_malformada),
                        carrinho=replace(
                            carrinho,
                            endereco_solicitado=(
                                " ".join(texto.split()) if rua_correcao else None
                            ),
                            endereco_cep_solicitado=None,
                            endereco_numero_solicitado=(
                                numero_correcao or sugestao.numero
                            ),
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                            entrega=None,
                        ),
                        auditoria=(
                            *runtime.resultado.auditoria,
                            (
                                "cep_invalido_digitos",
                                str(len(tentativa_malformada)),
                            ),
                        ),
                    ),
                )
            tem_correcao = bool(
                (cep_correcao and cep_correcao != sugestao.cep)
                or (
                    numero_correcao
                    and numero_correcao.casefold() != sugestao.numero.casefold()
                )
                or rua_correcao
            )
            if (
                _recusa_endereco(texto) or _numero_escolha(texto) == 2
            ) and not tem_correcao:
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=(EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA),
                        mensagem=(
                            "Sem problema, descartei esse endereço. "
                            "Me passa a correção: outro CEP, outro "
                            "número ou a rua certa."
                        ),
                        carrinho=replace(
                            carrinho,
                            endereco_solicitado=None,
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                        ),
                        auditoria=(
                            *runtime.resultado.auditoria,
                            ("confirmacao_endereco", "recusado"),
                        ),
                    ),
                )
            if tem_correcao:
                return self._consultar_endereco_canal(
                    runtime,
                    cep=cep_correcao or sugestao.cep,
                    numero=numero_correcao or sugestao.numero,
                    endereco_texto=(" ".join(texto.split()) if rua_correcao else None),
                )
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    mensagem=(
                        f"Encontrei: {sugestao.rotulo_confirmacao}. "
                        "É esse o endereço de entrega?\n"
                        "1. Sim, confirmar\n"
                        "2. Não, corrigir"
                    ),
                ),
            )

        if estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA:
            normalizado = texto.casefold()
            oferta_salvo_atual = "endereço salvo?" in (
                runtime.resultado.mensagem.casefold()
            )
            if (
                "endereço salvo" in normalizado
                or "endereco salvo" in normalizado
                or (
                    oferta_salvo_atual
                    and (_confirma_endereco(texto) or _numero_escolha(texto) == 1)
                )
            ):
                try:
                    return self._runtime.usar_ultimo_endereco_salvo(
                        runtime_anterior=runtime
                    )
                except (
                    ErroAssistenteAtendimento,
                    LookupError,
                    ValueError,
                ):
                    return ResultadoRuntimeAssistente(
                        contexto=runtime.contexto,
                        resultado=replace(
                            runtime.resultado,
                            mensagem=(
                                "Não achei um endereço salvo válido. "
                                "Me passa o CEP e o número do imóvel."
                            ),
                            auditoria=tuple(
                                (k, v)
                                for k, v in runtime.resultado.auditoria
                                if k != "endereco_salvo_ofertado"
                            ),
                        ),
                    )
            if _modalidade(texto) is ModalidadePedidoAtendimento.RETIRADA:
                return self._runtime.definir_modalidade(
                    runtime_anterior=runtime,
                    modalidade=ModalidadePedidoAtendimento.RETIRADA,
                )

            if (
                dict(runtime.resultado.auditoria).get("envio_pendente") == "1"
                and _numero_escolha(texto) in {1, 2}
                and not _cep(texto)
            ):
                # Cliente não viu a pergunta de endereço (envio falhou):
                # repetir 1/2 é a opção de modalidade, não o imóvel.
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        mensagem=("Para entrega, me passa o CEP e o número do imóvel."),
                    ),
                )
            carrinho_anterior = runtime.resultado.carrinho
            # Pagamento dito junto continua aproveitado; endereço é
            # tratado abaixo com CEP+número, sem cotação direta.
            dados = _extrair_dados(texto)
            if (
                (dados["pagamento"] is not None or dados["troco_para"] is not None)
                and carrinho_anterior is not None
                and hasattr(self._runtime, "aplicar_dados_coletados")
            ):
                runtime = self._runtime.aplicar_dados_coletados(
                    runtime_anterior=runtime,
                    modalidade=None,
                    endereco_texto=None,
                    pagamento=dados["pagamento"],
                    troco_para=dados["troco_para"],
                    momento_pagamento=dados.get("momento_pagamento"),
                )
            carrinho = runtime.resultado.carrinho
            if carrinho is None:
                return runtime

            cep_pendente = carrinho.endereco_cep_solicitado or dict(
                runtime.resultado.auditoria
            ).get("cep_anotado")
            numero_pendente = carrinho.endereco_numero_solicitado
            endereco_guardado = carrinho.endereco_solicitado
            if endereco_guardado:
                cep_pendente = cep_pendente or _cep(endereco_guardado)
                numero_pendente = numero_pendente or _numero_imovel(
                    endereco_guardado, cep=cep_pendente
                )
            rua_guardada = (
                _rua_informada(endereco_guardado) if endereco_guardado else None
            )
            if endereco_guardado and rua_guardada is None and (
                _frase_meta_endereco(endereco_guardado)
            ):
                # Estado poluído de versão anterior: frase do cliente
                # guardada como se fosse rua. Descarta o parcial.
                endereco_guardado = None

            ceps_distintos = _ceps_distintos(texto)
            rua_texto = _rua_informada(texto)
            if len(ceps_distintos) > 1:
                numero_dito = _numero_imovel(texto)
                carrinho_novo = replace(
                    carrinho,
                    endereco_solicitado=(
                        " ".join(
                            re.sub(
                                r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)",
                                " ",
                                texto,
                            ).split()
                        )
                        .strip(" ,;-")
                        .removesuffix(" ou")
                        .strip(" ,;-")
                        if rua_texto
                        else rua_guardada
                    ),
                    endereco_cep_solicitado=None,
                    endereco_numero_solicitado=(numero_dito or numero_pendente),
                    endereco_sugerido=None,
                    endereco_confirmado=False,
                )
                formatados = " e ".join(
                    f"{cep[:5]}-{cep[5:]}" for cep in ceps_distintos
                )
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=(
                            f"Você me passou dois CEPs: {formatados}. "
                            "Qual é o CEP certo do endereço de entrega? "
                            "Me manda só ele."
                        ),
                        carrinho=carrinho_novo,
                        auditoria=tuple(
                            (k, v)
                            for k, v in runtime.resultado.auditoria
                            if k
                            not in {
                                "cep_anotado",
                                "cep_ambiguo",
                                "endereco_salvo_ofertado",
                            }
                        )
                        + (("cep_ambiguo", ",".join(ceps_distintos)),),
                    ),
                )

            cep_dito = _cep(texto)
            tentativa = _tentativa_cep(texto)
            if cep_dito is None and tentativa is not None and len(tentativa) == 8:
                cep_dito = tentativa
            numero_dito = _numero_imovel(texto, cep=cep_dito or cep_pendente)
            # Na oferta de endereço salvo, 1/2 são opções da lista,
            # não número do imóvel.
            if oferta_salvo_atual and _numero_escolha(texto) in {1, 2}:
                numero_dito = None
                if _numero_escolha(texto) == 2 and not cep_dito and not rua_texto:
                    return ResultadoRuntimeAssistente(
                        contexto=runtime.contexto,
                        resultado=replace(
                            runtime.resultado,
                            mensagem=(
                                "Para entrega, me passa o CEP e o número do imóvel."
                            ),
                            carrinho=replace(
                                carrinho,
                                endereco_sugerido=None,
                                endereco_confirmado=False,
                            ),
                            auditoria=tuple(
                                (k, v)
                                for k, v in runtime.resultado.auditoria
                                if k != "endereco_salvo_ofertado"
                            ),
                        ),
                    )

            tentativa_malformada = _cep_malformado(texto)
            if tentativa_malformada is not None:
                # CEP malformado nunca é mascarado pelo CEP pendente
                # de conversa anterior: avisa e pede correção antes
                # de consultar o Maps. O número dito/pendente e a rua
                # continuam aproveitados; o CEP antigo é descartado
                # para não voltar em silêncio no próximo turno.
                auditoria_malformado = tuple(
                    (k, v)
                    for k, v in runtime.resultado.auditoria
                    if k not in {"cep_anotado", "endereco_salvo_ofertado"}
                ) + (
                    (
                        "cep_invalido_digitos",
                        str(len(tentativa_malformada)),
                    ),
                )
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=_mensagem_cep_malformado(tentativa_malformada),
                        carrinho=replace(
                            carrinho,
                            endereco_solicitado=(
                                " ".join(texto.split())
                                if rua_texto
                                else endereco_guardado
                            ),
                            endereco_cep_solicitado=None,
                            endereco_numero_solicitado=(
                                numero_dito or numero_pendente
                            ),
                            endereco_sugerido=None,
                            endereco_confirmado=False,
                            entrega=None,
                        ),
                        auditoria=auditoria_malformado,
                    ),
                )

            cep = cep_dito or cep_pendente
            numero = numero_dito or numero_pendente
            endereco_texto = None
            if rua_texto:
                endereco_texto = " ".join(texto.split())
            elif cep_dito:
                # CEP válido (novo ou reinformado) limpa o parcial
                # guardado (rua/bairro de tentativa anterior, inclusive
                # estado poluído) e reconsulta o Maps só com
                # CEP+número, sem carregar texto antigo.
                endereco_texto = None
            elif rua_guardada and cep and numero:
                # Resposta ao "qual é o bairro?" após rua já informada.
                # Frase meta ("puxa pelo cep") ou saudação não é bairro:
                # reconsulta limpa só com CEP+número.
                palavras = re.findall(r"[A-Za-zÀ-ÿ]{2,}", texto)
                if (
                    not numero_dito
                    and palavras
                    and len(palavras) <= 5
                    and not _frase_meta_endereco(texto)
                    and not _confirma_endereco(texto)
                    and not _recusa_endereco(texto)
                ):
                    bairro = " ".join(texto.strip(" ,;:-").split())
                    endereco_texto = f"{rua_guardada}, {numero}, {bairro}"
                elif _frase_meta_endereco(texto):
                    endereco_texto = None
                else:
                    endereco_texto = endereco_guardado
            elif endereco_guardado and cep and numero and rua_guardada:
                endereco_texto = endereco_guardado

            auditoria_limpa = tuple(
                (k, v)
                for k, v in runtime.resultado.auditoria
                if k not in {"cep_anotado", "endereco_salvo_ofertado"}
            )
            if cep and numero:
                runtime_limpo = ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(runtime.resultado, auditoria=auditoria_limpa),
                )
                return self._consultar_endereco_canal(
                    runtime_limpo,
                    cep=cep,
                    numero=numero,
                    endereco_texto=endereco_texto,
                )

            if cep_dito is None and tentativa is not None and len(tentativa) != 8:
                mensagem = (
                    f"Esse CEP veio com {len(tentativa)} dígitos — o CEP "
                    "tem 8 dígitos, no formato 00000-000. Confere e me "
                    "manda o CEP de novo?"
                )
                auditoria = (
                    *auditoria_limpa,
                    ("cep_invalido_digitos", str(len(tentativa))),
                )
            elif cep and not numero:
                mensagem = (
                    f"Anotei o CEP {cep[:5]}-{cep[5:]}. Qual é o número do imóvel?"
                )
                auditoria = auditoria_limpa
            elif numero and not cep:
                mensagem = f"Anotei o número {numero}. Qual é o CEP?"
                auditoria = auditoria_limpa
            elif rua_texto:
                mensagem = "Anotei a rua. Me passa o CEP e o número do imóvel."
                auditoria = auditoria_limpa
            else:
                # "Sim" genérico fora da confirmação não confirma
                # sugestão antiga nem endereço salvo de outra etapa.
                mensagem = "Para entrega, me passa o CEP e o número do imóvel."
                auditoria = auditoria_limpa
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                    mensagem=mensagem,
                    carrinho=replace(
                        carrinho,
                        endereco_solicitado=(
                            " ".join(texto.split()) if rua_texto else endereco_guardado
                        ),
                        endereco_cep_solicitado=cep,
                        endereco_numero_solicitado=numero,
                        endereco_sugerido=None,
                        endereco_confirmado=False,
                    ),
                    auditoria=auditoria,
                ),
            )

        if estado is EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR:
            escolha = _escolha_pagamento_texto(texto)
            if escolha == OPCAO_NA_ENTREGA:
                return self._runtime.escolher_opcao_pagamento(
                    runtime_anterior=runtime, opcao=OPCAO_NA_ENTREGA
                )
            carrinho = runtime.resultado.carrinho
            nome_conhecido = (
                carrinho.cliente_nome if carrinho else None
            ) or runtime.contexto.cliente.nome
            pagador = _parse_pagador(texto, nome_conhecido=nome_conhecido)
            if pagador is None:
                if _tentativas(runtime, "tentativas_pagador") >= 2:
                    return self._handoff_resultado(
                        runtime=runtime,
                        motivo="dados_pagador_nao_resolvidos",
                    )
                return _com_tentativa(
                    runtime,
                    "tentativas_pagador",
                    "Não consegui validar os dados para gerar a cobrança. "
                    "Me passa seu nome completo, CPF e e-mail, por "
                    "exemplo: Maria Silva, 123.456.789-09, "
                    "maria@email.com. Se preferir, responda na entrega "
                    "para pagar na entrega/retirada.",
                )
            return self._runtime.definir_pagador(
                runtime_anterior=runtime, pagador=pagador
            )

        if estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO:
            opcoes_exibidas = _opcoes_pagamento_auditoria(runtime)
            if not opcoes_exibidas:
                opcoes_exibidas = list(
                    opcoes_pagamento_iniciais(self._runtime.opcoes_pagamento(runtime))
                )
            numero = _numero_escolha(texto)
            if (
                numero is not None
                and opcoes_exibidas
                and 1 <= numero <= len(opcoes_exibidas)
            ):
                try:
                    return self._runtime.escolher_opcao_pagamento(
                        runtime_anterior=runtime,
                        opcao=opcoes_exibidas[numero - 1],
                        valor_para_troco=_troco_para(texto),
                    )
                except ErroAssistenteAtendimento:
                    pass
            escolha = _escolha_pagamento_texto(texto)
            if escolha == OPCAO_NA_ENTREGA and (
                not opcoes_exibidas or OPCAO_NA_ENTREGA in opcoes_exibidas
            ):
                return self._runtime.escolher_opcao_pagamento(
                    runtime_anterior=runtime, opcao=OPCAO_NA_ENTREGA
                )
            if isinstance(escolha, tuple):
                metodo_escolhido, momento_escolhido = escolha
                # Na segunda pergunta (na entrega), dinheiro/maquininha
                # são a resposta; Pix/cartão agora também pode trocar.
                try:
                    return self._runtime.definir_pagamento(
                        runtime_anterior=runtime,
                        metodo=metodo_escolhido,
                        valor_para_troco=_troco_para(texto),
                        momento=momento_escolhido,
                    )
                except ErroAssistenteAtendimento as exc:
                    if exc.codigo in {
                        "pix_agora_indisponivel",
                        "cartao_agora_indisponivel",
                    }:
                        opcoes_reais = self._runtime.opcoes_pagamento(runtime)
                        chaves = opcoes_pagamento_iniciais(opcoes_reais)
                        rotulos = {
                            OPCAO_PIX_AGORA: "Pix agora",
                            OPCAO_CARTAO_AGORA: "Cartão agora (link seguro)",
                            OPCAO_NA_ENTREGA: "Na entrega/retirada",
                        }
                        lista = "\n".join(
                            f"{i}. {rotulos[chave]}"
                            for i, chave in enumerate(chaves, start=1)
                        )
                        return ResultadoRuntimeAssistente(
                            contexto=runtime.contexto,
                            resultado=replace(
                                runtime.resultado,
                                mensagem=(
                                    "Essa forma online não está disponível "
                                    "nesta loja no momento. Como você "
                                    f"prefere pagar?\n{lista}\n"
                                    "Responda com o número ou o nome."
                                ),
                                auditoria=(
                                    *runtime.resultado.auditoria,
                                    (
                                        "opcoes_pagamento",
                                        ",".join(chaves),
                                    ),
                                ),
                            ),
                        )
                    raise
            if _tentativas(runtime, "tentativas_pagamento") >= 1:
                return self._handoff_resultado(
                    runtime=runtime,
                    motivo="forma_pagamento_nao_resolvida",
                )
            etapa_na_entrega = bool(opcoes_exibidas) and all(
                chave
                in {
                    OPCAO_DINHEIRO,
                    OPCAO_MAQUININHA_CREDITO,
                    OPCAO_MAQUININHA_DEBITO,
                }
                for chave in opcoes_exibidas
            )
            if etapa_na_entrega:
                pergunta = (
                    "Na entrega/retirada, como você prefere?\n"
                    "1. Dinheiro\n"
                    "2. Cartão na maquininha (crédito)\n"
                    "3. Cartão na maquininha (débito)\n"
                    "Responda com o número ou o nome."
                )
            else:
                opcoes_reais = self._runtime.opcoes_pagamento(runtime)
                chaves = opcoes_pagamento_iniciais(opcoes_reais)
                rotulos = {
                    OPCAO_PIX_AGORA: "Pix agora",
                    OPCAO_CARTAO_AGORA: "Cartão agora (link seguro)",
                    OPCAO_NA_ENTREGA: "Na entrega/retirada",
                }
                lista = "\n".join(
                    f"{i}. {rotulos[chave]}" for i, chave in enumerate(chaves, start=1)
                )
                pergunta = (
                    "Não entendi a forma de pagamento. Como você "
                    f"prefere pagar?\n{lista}\n"
                    "Responda com o número ou o nome."
                )
            return _com_tentativa(runtime, "tentativas_pagamento", pergunta)

        if estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE:
            carrinho = runtime.resultado.carrinho
            if carrinho is None or carrinho.pagamento is None:
                return self._handoff_resultado(
                    runtime=runtime,
                    motivo="estado_confirmacao_inconsistente",
                )
            escolha = _escolha_pagamento_texto(texto)
            if escolha == OPCAO_NA_ENTREGA and carrinho.pagamento.online:
                return self._runtime.escolher_opcao_pagamento(
                    runtime_anterior=runtime, opcao=OPCAO_NA_ENTREGA
                )
            if isinstance(escolha, tuple):
                metodo_novo, momento_novo = escolha
                troco_novo = _troco_para(texto)
                if (
                    metodo_novo is not carrinho.pagamento.metodo
                    or momento_novo is not carrinho.pagamento.momento
                    or (
                        troco_novo is not None
                        and troco_novo != carrinho.pagamento.valor_para_troco
                    )
                ):
                    try:
                        return self._runtime.definir_pagamento(
                            runtime_anterior=runtime,
                            metodo=metodo_novo,
                            valor_para_troco=troco_novo,
                            momento=momento_novo,
                        )
                    except ErroAssistenteAtendimento as exc:
                        if exc.codigo in {
                            "pix_agora_indisponivel",
                            "cartao_agora_indisponivel",
                        }:
                            return ResultadoRuntimeAssistente(
                                contexto=runtime.contexto,
                                resultado=replace(
                                    runtime.resultado,
                                    mensagem=(
                                        "Essa forma online não está "
                                        "disponível nesta loja no "
                                        "momento. " + runtime.resultado.mensagem
                                    ),
                                ),
                            )
                        raise
            if not _afirmativo(texto):
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        mensagem=(
                            "Nada foi confirmado ainda. " + runtime.resultado.mensagem
                        ),
                    ),
                )
            final = self._runtime.confirmar(
                runtime_anterior=runtime,
                confirmacao_cliente=True,
                fingerprint_confirmado=carrinho.fingerprint,
                metodo=carrinho.pagamento.metodo,
                idempotency_key=f"wa:{mensagem_id}:checkout",
            )
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=final,
            )

        if estado is EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE:
            # Primeiro a verdade: consulta autoritativa ao provedor.
            verificado = self._runtime.verificar_pagamento_online(
                runtime_anterior=runtime
            )
            if verificado.resultado.estado is EstadoAtendimento.CHECKOUT_REGISTRADO:
                return verificado
            status_auditoria = dict(verificado.resultado.auditoria).get(
                "cobranca_online_status"
            )
            if status_auditoria == "divergente":
                return self._handoff_resultado(
                    runtime=verificado,
                    motivo="pagamento_valor_divergente",
                    mensagem_contexto=verificado.resultado.mensagem,
                )
            escolha = _escolha_pagamento_texto(texto)
            quer_trocar = escolha is not None and not _ja_paguei(texto)
            if _pede_tentar_novo(texto) or (
                status_auditoria in {"expirado", "recusado", "cancelado"}
                and _afirmativo(texto)
            ):
                return self._runtime.regerar_cobranca_online(
                    runtime_anterior=verificado
                )
            if quer_trocar:
                checkout_atual = verificado.resultado.checkout
                carrinho_atual = verificado.resultado.carrinho
                if escolha == OPCAO_NA_ENTREGA:
                    # Abre a segunda pergunta sem perder o pedido: a
                    # troca efetiva acontece na escolha dinheiro/
                    # maquininha; aqui só perguntamos como paga.
                    return ResultadoRuntimeAssistente(
                        contexto=verificado.contexto,
                        resultado=replace(
                            verificado.resultado,
                            mensagem=(
                                "Sem problema, seu pedido e endereço "
                                "continuam guardados. Na "
                                "entrega/retirada, como você prefere?\n"
                                "1. Dinheiro\n"
                                "2. Cartão na maquininha (crédito)\n"
                                "3. Cartão na maquininha (débito)\n"
                                "Responda com o número ou o nome."
                            ),
                            auditoria=(
                                *verificado.resultado.auditoria,
                                (
                                    "opcoes_pagamento",
                                    ",".join(opcoes_pagamento_na_entrega()),
                                ),
                                ("troca_forma_pendente", "na_entrega"),
                            ),
                        ),
                    )
                metodo_troca, momento_troca = escolha  # type: ignore[misc]
                if (
                    checkout_atual is not None
                    and carrinho_atual is not None
                    and carrinho_atual.pagamento is not None
                    and metodo_troca is carrinho_atual.pagamento.metodo
                    and momento_troca is carrinho_atual.pagamento.momento
                    and status_auditoria not in {"expirado", "recusado", "cancelado"}
                ):
                    # Mesma forma: só relembra a cobrança pendente.
                    return verificado
                try:
                    return self._runtime.trocar_forma_pagamento(
                        runtime_anterior=verificado,
                        metodo=metodo_troca,
                        momento=momento_troca,
                        idempotency_key=f"wa:{mensagem_id}:troca",
                        valor_para_troco=_troco_para(texto),
                    )
                except Exception as exc:  # noqa: BLE001 - nunca silêncio
                    codigo = str(exc)
                    if "divergencia" in codigo:
                        return self._handoff_resultado(
                            runtime=verificado,
                            motivo="pagamento_valor_divergente",
                            mensagem_contexto=verificado.resultado.mensagem,
                        )
                    return ResultadoRuntimeAssistente(
                        contexto=verificado.contexto,
                        resultado=replace(
                            verificado.resultado,
                            mensagem=(
                                "Não consegui trocar a forma de "
                                "pagamento agora, mas seu pedido "
                                "continua guardado. Quer tentar de "
                                "novo ou prefere pagar na "
                                "entrega/retirada?"
                            ),
                        ),
                    )
            numero = _numero_escolha(texto)
            opcoes_exibidas = _opcoes_pagamento_auditoria(verificado)
            if (
                numero is not None
                and opcoes_exibidas
                and 1 <= numero <= len(opcoes_exibidas)
                and dict(verificado.resultado.auditoria).get("troca_forma_pendente")
                == "na_entrega"
            ):
                mapa = {
                    OPCAO_DINHEIRO: (
                        MetodoPagamento.DINHEIRO,
                        MomentoPagamentoAtendimento.NA_ENTREGA,
                    ),
                    OPCAO_MAQUININHA_CREDITO: (
                        MetodoPagamento.CARTAO_CREDITO,
                        MomentoPagamentoAtendimento.NA_ENTREGA,
                    ),
                    OPCAO_MAQUININHA_DEBITO: (
                        MetodoPagamento.CARTAO_DEBITO,
                        MomentoPagamentoAtendimento.NA_ENTREGA,
                    ),
                }
                metodo_troca, momento_troca = mapa[opcoes_exibidas[numero - 1]]
                try:
                    return self._runtime.trocar_forma_pagamento(
                        runtime_anterior=verificado,
                        metodo=metodo_troca,
                        momento=momento_troca,
                        idempotency_key=f"wa:{mensagem_id}:troca",
                        valor_para_troco=_troco_para(texto),
                    )
                except Exception:  # noqa: BLE001 - nunca silêncio
                    return ResultadoRuntimeAssistente(
                        contexto=verificado.contexto,
                        resultado=replace(
                            verificado.resultado,
                            mensagem=(
                                "Não consegui trocar a forma de "
                                "pagamento agora, mas seu pedido "
                                "continua guardado. Quer tentar de "
                                "novo ou prefere falar com um "
                                "atendente?"
                            ),
                        ),
                    )
            return verificado

        if estado is EstadoAtendimento.CHECKOUT_REGISTRADO:
            checkout = runtime.resultado.checkout
            if checkout is None:
                return self._handoff_resultado(
                    runtime=runtime,
                    motivo="checkout_ausente_no_acompanhamento",
                )
            db = self._session_factory()
            try:
                snapshot = self.consultar_status(
                    session=db,
                    contexto=runtime.contexto.contexto_execucao,
                    pedido_id=checkout.pedido_id,
                    pagamento_id=checkout.pagamento_id,
                )
            finally:
                db.close()
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    mensagem=_mensagem_snapshot(snapshot),
                ),
            )

        return runtime

    def _envelope(
        self,
        *,
        contexto: ContextoExecucao,
        mensagem: MensagemWhatsAppEntrada,
        sender_hash: str,
        provedor: str,
    ) -> EnvelopeMensagem:
        event_uuid = uuid5(
            NAMESPACE_URL,
            f"{contexto.tenant_id}:{contexto.unidade_id}:wa:{mensagem.mensagem_id}",
        )
        return EnvelopeMensagem(
            event_id=EventoId(str(event_uuid)),
            event_type="assistente.whatsapp.mensagem_recebida",
            aggregate_id=mensagem.mensagem_id,
            aggregate_type="mensagem_canal",
            tenant_id=TenantId(contexto.tenant_id),
            unidade_id=UnidadeId(contexto.unidade_id),
            correlation_id=CorrelationId(contexto.correlation_id),
            causation_id=None,
            idempotency_key=IdempotencyKey(
                f"{provedor}:message:{mensagem.mensagem_id}"
            ),
            occurred_at=datetime.now(timezone.utc),
            payload={
                "canal": "whatsapp",
                "tipo": mensagem.tipo,
                "sender_hash": sender_hash,
                "provedor": provedor,
            },
            version=1,
        )

    def _auditar(
        self,
        *,
        session: Session,
        contexto: ContextoExecucao,
        mensagem_id: str,
        resultado: str,
        estado: str,
        provedor: str,
    ) -> None:
        RepositorioAuditoriaSQLAlchemy(session).adicionar(
            EventoAuditoria(
                audit_id=str(
                    uuid5(NAMESPACE_URL, f"audit:{contexto.correlation_id}:{resultado}")
                ),
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                usuario_id=contexto.usuario_id,
                papel_efetivo=None,
                acao="assistente_atendimento.canal_whatsapp",
                recurso_tipo="mensagem_canal",
                recurso_id=mensagem_id,
                resultado=resultado,
                motivo="runtime de canal governado",
                correlation_id=contexto.correlation_id,
                timestamp=datetime.now(timezone.utc),
                origem=f"{provedor}_whatsapp_webhook_v1",
                politica="assistente_channel_runtime_v1",
                causation_id=contexto.causation_id,
                metadata=(
                    ("estado", estado),
                    ("canal", "whatsapp"),
                    ("provedor", provedor),
                ),
            )
        )

    def _registrar_retorno_envio(
        self,
        *,
        contexto: ContextoExecucao,
        mensagem: MensagemWhatsAppEntrada,
        provedor: str,
        runtime_atual: ResultadoRuntimeAssistente,
        origem: _OrigemEnvioResposta,
        outbound_id: str | None,
        falha: bool,
    ) -> bool:
        """Registra retorno do provedor sem regredir estado mais novo.

        Verificação (conversa, mensagem de entrada, proposta e versão) e
        gravação acontecem na mesma transação, com CAS pela versão de
        origem no UPDATE. Se o estado avançou, só a auditoria registra o
        retorno tardio: carrinho, proposta e metadados da resposta mais
        recente ficam intactos, e erro tardio não marca reenvio pendente.
        """
        if falha:
            falhas = _tentativas(runtime_atual, "falhas_envio") + 1
            runtime_gravar = ResultadoRuntimeAssistente(
                contexto=runtime_atual.contexto,
                resultado=replace(
                    runtime_atual.resultado,
                    auditoria=(
                        *(
                            (k, v)
                            for k, v in runtime_atual.resultado.auditoria
                            if k not in {"envio_pendente", "falhas_envio"}
                        ),
                        ("envio_pendente", "1"),
                        ("falhas_envio", str(falhas)),
                    ),
                ),
            )
            resultado_vigente = "falha_envio_reenvio_pendente"
            resultado_avancado = "falha_envio_estado_avancado"
        else:
            runtime_gravar = runtime_atual
            carrinho_atual = runtime_atual.resultado.carrinho
            if (
                runtime_atual.resultado.estado
                is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
                and carrinho_atual is not None
                and carrinho_atual.endereco_sugerido is not None
                and carrinho_atual.endereco_sugerido.mensagem_proposta_id
                != outbound_id
            ):
                # Vincula proposta à mensagem enviada: citação antiga
                # não confirma proposta corrigida posterior.
                runtime_gravar = ResultadoRuntimeAssistente(
                    contexto=runtime_atual.contexto,
                    resultado=replace(
                        runtime_atual.resultado,
                        carrinho=replace(
                            carrinho_atual,
                            endereco_sugerido=replace(
                                carrinho_atual.endereco_sugerido,
                                mensagem_proposta_id=outbound_id or "",
                            ),
                        ),
                    ),
                )
            resultado_vigente = "resposta_enviada"
            resultado_avancado = "resposta_enviada_estado_avancado"

        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            store = EncryptedSQLAlchemyChannelStateStore(db)
            atual = store.obter(
                contexto=contexto,
                canal="whatsapp",
                recipient=mensagem.remetente,
            )
            vigente = (
                atual is not None
                and atual.conversa_id == origem.conversa_id
                and atual.versao == origem.versao_estado
                and atual.ultimo_inbound_id == origem.mensagem_entrada_id
                and _identidade_proposta_persistida(atual.state)
                == origem.proposta
            )
            if vigente and atual is not None:
                store.salvar(
                    contexto=contexto,
                    canal="whatsapp",
                    recipient=mensagem.remetente,
                    conversa_id=atual.conversa_id,
                    estado=runtime_atual.resultado.estado.value,
                    state=_serializar_runtime(runtime_gravar),
                    pedido_id=atual.pedido_id,
                    pagamento_id=atual.pagamento_id,
                    entrega_id=atual.entrega_id,
                    ultimo_inbound_id=atual.ultimo_inbound_id,
                    ultimo_outbound_id=(
                        origem.ultimo_outbound_id if falha else outbound_id
                    ),
                    ultimo_status_hash=atual.ultimo_status_hash,
                    versao_esperada=origem.versao_estado,
                )
            self._auditar(
                session=db,
                contexto=contexto,
                mensagem_id=mensagem.mensagem_id,
                resultado=resultado_vigente if vigente else resultado_avancado,
                estado=runtime_atual.resultado.estado.value,
                provedor=provedor,
            )
            uow.commit()
            return vigente
        except RuntimeError as exc:
            uow.rollback()
            if str(exc) != "estado_canal_concorrente":
                raise
        finally:
            db.close()
        # CAS perdeu para uma gravação simultânea: estado avançou entre a
        # verificação e o UPDATE. Registra só na auditoria.
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            self._auditar(
                session=db,
                contexto=contexto,
                mensagem_id=mensagem.mensagem_id,
                resultado=resultado_avancado,
                estado=runtime_atual.resultado.estado.value,
                provedor=provedor,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()
        return False

    def processar_mensagem(
        self,
        *,
        tenant_id: str,
        unidade_id: str,
        mensagem: MensagemWhatsAppEntrada,
        adapter: PortaWhatsAppAdapter,
    ) -> ResultadoMensagemCanal:
        contexto = self._contexto(
            tenant_id=tenant_id,
            unidade_id=unidade_id,
            mensagem_id=mensagem.mensagem_id,
        )
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            store = EncryptedSQLAlchemyChannelStateStore(db)
            sender_hash = store.sender_hash(
                tenant_id=tenant_id,
                unidade_id=unidade_id,
                canal="whatsapp",
                recipient=mensagem.remetente,
            )
            existente = store.obter(
                contexto=contexto,
                canal="whatsapp",
                recipient=mensagem.remetente,
            )
            if (
                existente is not None
                and existente.ultimo_inbound_id == mensagem.mensagem_id
            ):
                return ResultadoMensagemCanal(
                    mensagem_id=mensagem.mensagem_id,
                    duplicada=True,
                    outbound_id=existente.ultimo_outbound_id,
                    estado=existente.estado,
                    handoff=existente.estado == EstadoAtendimento.HANDOFF_HUMANO.value,
                )
            envelope = self._envelope(
                contexto=contexto,
                mensagem=mensagem,
                sender_hash=sender_hash,
                provedor=adapter.provedor,
            )
            inbox = RepositorioInboxSQLAlchemy(db)
            if inbox.ja_processada(
                envelope.tenant_id,
                envelope.unidade_id,
                envelope.idempotency_key,
            ):
                return ResultadoMensagemCanal(
                    mensagem_id=mensagem.mensagem_id,
                    duplicada=True,
                    outbound_id=existente.ultimo_outbound_id if existente else None,
                    estado=existente.estado if existente else None,
                    handoff=bool(
                        existente
                        and existente.estado == EstadoAtendimento.HANDOFF_HUMANO.value
                    ),
                )

            conversa_id = (
                existente.conversa_id
                if existente is not None
                else str(
                    uuid5(
                        NAMESPACE_URL,
                        f"{tenant_id}:{unidade_id}:whatsapp:{sender_hash}",
                    )
                )
            )
            nome_publico = self._nome_publico(db, contexto)
            previous = None
            if existente is not None and existente.state is not None:
                previous = _restaurar_runtime(
                    payload=existente.state,
                    contexto_solicitante=contexto,
                    conversa_id=conversa_id,
                    session=db,
                )
                # Pedido em andamento parado há 2h+ expira: a próxima
                # mensagem (ex.: saudação) começa atendimento novo, sem
                # retomar coleta de endereço/carrinho antigos.
                if _estado_conversa_expirado(
                    previous.resultado.estado,
                    existente.atualizado_em,
                    datetime.now(timezone.utc),
                ):
                    previous = None
                # Handoff parado há 2h+ reabre: próxima mensagem começa
                # atendimento novo com a IA em vez de silêncio eterno.
                atualizado_em = existente.atualizado_em
                if atualizado_em is not None and atualizado_em.tzinfo is None:
                    atualizado_em = atualizado_em.replace(tzinfo=timezone.utc)
                if (
                    previous is not None
                    and previous.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
                    and atualizado_em is not None
                    and datetime.now(timezone.utc) - atualizado_em >= timedelta(hours=2)
                ):
                    # Retoma do salvo (Fase B): não repergunta o que já tem.
                    carrinho_old = previous.resultado.carrinho
                    if previous.resultado.checkout is not None:
                        estado_old = EstadoAtendimento.CHECKOUT_REGISTRADO
                    elif carrinho_old is None or not carrinho_old.itens:
                        estado_old = EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
                    elif (
                        carrinho_old.modalidade
                        is ModalidadePedidoAtendimento.INDEFINIDA
                    ):
                        estado_old = EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
                    elif (
                        carrinho_old.modalidade is ModalidadePedidoAtendimento.ENTREGA
                        and carrinho_old.entrega is None
                        and carrinho_old.endereco_sugerido is not None
                        and not carrinho_old.endereco_confirmado
                    ):
                        estado_old = (
                            EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
                        )
                    elif (
                        carrinho_old.modalidade is ModalidadePedidoAtendimento.ENTREGA
                        and carrinho_old.entrega is None
                    ):
                        estado_old = EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
                    elif carrinho_old.pagamento is None:
                        estado_old = EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO
                    else:
                        estado_old = EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE
                    previous = ResultadoRuntimeAssistente(
                        contexto=previous.contexto,
                        resultado=replace(
                            previous.resultado, estado=estado_old, handoff_motivo=None
                        ),
                    )
        finally:
            db.close()

        # Nunca silêncio (Fase A): se o envio anterior falhou, a pergunta
        # pendente guardada no estado é reenviada nesta mensagem.
        envio_pendente = (
            previous is not None
            and dict(previous.resultado.auditoria).get("envio_pendente") == "1"
        )
        mensagem_pendente = (
            previous.resultado.mensagem.strip() if envio_pendente else ""
        )
        conversa_nova = previous is None

        cota_ia = None
        if mensagem.tipo in {"text", "audio"} and not (
            previous is not None
            and previous.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
        ):
            cota_ia = self._registrar_cota_ia(
                tenant_id=tenant_id,
                unidade_id=unidade_id,
                sender_hash=sender_hash,
                mensagem_id=mensagem.mensagem_id,
            )

        if cota_ia is not None and not cota_ia.liberado:
            runtime_atual = self._handoff_resultado(
                runtime=(
                    previous
                    if previous is not None
                    else _runtime_inicial_sem_ia(
                        contexto=contexto,
                        conversa_id=conversa_id,
                        mensagem="",
                    )
                ),
                motivo=f"cota_atendimentos_ia:{cota_ia.motivo}",
            )
        elif mensagem.tipo == "text":
            texto = (mensagem.texto or "").strip()
            if not texto:
                raise ValueError("mensagem_whatsapp_texto_vazio")
            if previous is None:
                runtime_atual = self._runtime.interpretar_texto(
                    contexto_solicitante=contexto,
                    conversa_id=conversa_id,
                    mensagem_id=mensagem.mensagem_id,
                    identificador_cliente=mensagem.remetente,
                    mensagem=texto,
                    nome_publico=nome_publico,
                )
            else:
                runtime_atual = self._avancar(
                    runtime=previous,
                    texto=texto,
                    recipient=mensagem.remetente,
                    mensagem_id=mensagem.mensagem_id,
                    nome_publico=nome_publico,
                    contexto_solicitante=contexto,
                    mensagem_citada_id=mensagem.mensagem_citada_id,
                    texto_citado=mensagem.texto_citado,
                )
        elif mensagem.tipo == "audio":
            if (
                previous is not None
                and previous.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
            ):
                runtime_atual = ResultadoRuntimeAssistente(
                    contexto=previous.contexto,
                    resultado=replace(previous.resultado, mensagem=""),
                )
            else:
                try:
                    if mensagem.media_id is None:
                        raise ValueError("mensagem_whatsapp_audio_sem_midia")
                    audio, mime_type = adapter.baixar_audio_whatsapp(
                        media_id=mensagem.media_id,
                        mime_type_declarado=mensagem.mime_type,
                    )
                    if previous is None:
                        runtime_atual = self._runtime.interpretar_audio(
                            contexto_solicitante=contexto,
                            conversa_id=conversa_id,
                            mensagem_id=mensagem.mensagem_id,
                            identificador_cliente=mensagem.remetente,
                            audio=audio,
                            mime_type=mime_type,
                            nome_publico=nome_publico,
                        )
                    else:
                        texto = self._runtime.transcrever_audio(
                            contexto_solicitante=contexto,
                            mensagem_id=mensagem.mensagem_id,
                            audio=audio,
                            mime_type=mime_type,
                        )
                        if not (texto or "").strip():
                            raise ValueError("transcricao_audio_vazia")
                        runtime_atual = self._avancar(
                            runtime=previous,
                            texto=texto,
                            recipient=mensagem.remetente,
                            mensagem_id=mensagem.mensagem_id,
                            nome_publico=nome_publico,
                            contexto_solicitante=contexto,
                            mensagem_citada_id=mensagem.mensagem_citada_id,
                            texto_citado=mensagem.texto_citado,
                        )
                except Exception:  # noqa: BLE001 - áudio nunca cala
                    # Áudio incompreensível nunca cala nem vira handoff direto.
                    base = previous or _runtime_inicial_sem_ia(
                        contexto=contexto, conversa_id=conversa_id, mensagem=""
                    )
                    runtime_atual = ResultadoRuntimeAssistente(
                        contexto=base.contexto,
                        resultado=replace(
                            base.resultado,
                            mensagem=(
                                "Não consegui entender o áudio. Pode repetir ou "
                                "escrever seu pedido? Se preferir, peça o link do "
                                "cardápio que eu mando."
                            ),
                        ),
                    )
        elif (
            previous is not None
            and previous.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
        ):
            runtime_atual = ResultadoRuntimeAssistente(
                contexto=previous.contexto,
                resultado=replace(previous.resultado, mensagem=""),
            )
        else:
            if previous is None:
                previous = _runtime_inicial_sem_ia(
                    contexto=contexto,
                    conversa_id=conversa_id,
                    mensagem="Este tipo de mensagem precisa de atendimento humano.",
                )
            runtime_atual = self._handoff_resultado(
                runtime=previous,
                motivo=f"mensagem_whatsapp_nao_suportada:{mensagem.tipo}",
            )

        if conversa_nova:
            runtime_atual = self._com_link_na_saudacao(
                runtime_atual, tenant_id=tenant_id, unidade_id=unidade_id
            )
        if envio_pendente:
            auditoria = tuple(
                (k, v)
                for k, v in runtime_atual.resultado.auditoria
                if k != "envio_pendente"
            )
            mensagem_atual = runtime_atual.resultado.mensagem.strip()
            if not mensagem_atual:
                # Nem em handoff o cliente fica no vácuo depois de uma
                # falha nossa: reenvia a pergunta que não chegou.
                mensagem_final = mensagem_pendente
            else:
                mensagem_final = (
                    "Desculpe a demora, tive um problema aqui e minha "
                    f"mensagem anterior não chegou. {mensagem_atual}"
                )
            runtime_atual = ResultadoRuntimeAssistente(
                contexto=runtime_atual.contexto,
                resultado=replace(
                    runtime_atual.resultado,
                    mensagem=mensagem_final,
                    auditoria=auditoria,
                ),
            )

        checkout = runtime_atual.resultado.checkout
        origem_envio: _OrigemEnvioResposta | None = None
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            store = EncryptedSQLAlchemyChannelStateStore(db)
            estado_anterior = store.obter(
                contexto=contexto,
                canal="whatsapp",
                recipient=mensagem.remetente,
            )
            salvo = store.salvar(
                contexto=contexto,
                canal="whatsapp",
                recipient=mensagem.remetente,
                conversa_id=conversa_id,
                estado=runtime_atual.resultado.estado.value,
                state=_serializar_runtime(runtime_atual),
                pedido_id=checkout.pedido_id if checkout is not None else None,
                pagamento_id=checkout.pagamento_id if checkout is not None else None,
                entrega_id=checkout.entrega_id if checkout is not None else None,
                ultimo_inbound_id=mensagem.mensagem_id,
                ultimo_outbound_id=(
                    estado_anterior.ultimo_outbound_id
                    if estado_anterior is not None
                    else None
                ),
                ultimo_status_hash=(
                    estado_anterior.ultimo_status_hash
                    if estado_anterior is not None
                    else None
                ),
                versao_esperada=(
                    estado_anterior.versao if estado_anterior is not None else 0
                ),
            )
            origem_envio = _OrigemEnvioResposta(
                conversa_id=conversa_id,
                mensagem_entrada_id=mensagem.mensagem_id,
                versao_estado=salvo.versao,
                proposta=_identidade_proposta_runtime(runtime_atual),
                ultimo_outbound_id=salvo.ultimo_outbound_id,
            )
            envelope = self._envelope(
                contexto=contexto,
                mensagem=mensagem,
                sender_hash=store.sender_hash(
                    tenant_id=tenant_id,
                    unidade_id=unidade_id,
                    canal="whatsapp",
                    recipient=mensagem.remetente,
                ),
                provedor=adapter.provedor,
            )
            inbox = RepositorioInboxSQLAlchemy(db)
            if not inbox.ja_processada(
                envelope.tenant_id,
                envelope.unidade_id,
                envelope.idempotency_key,
            ):
                if (
                    db.get(
                        InboxEventoORM,
                        (tenant_id, unidade_id, str(envelope.idempotency_key)),
                    )
                    is None
                ):
                    inbox.registrar(envelope)
                inbox.marcar_processada(
                    envelope.tenant_id,
                    envelope.unidade_id,
                    envelope.idempotency_key,
                )
            self._auditar(
                session=db,
                contexto=contexto,
                mensagem_id=mensagem.mensagem_id,
                resultado="processado",
                estado=salvo.estado,
                provedor=adapter.provedor,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()

        if not runtime_atual.resultado.mensagem.strip():
            # Silêncio em handoff humano: mensagem registrada, sem outbound.
            return ResultadoMensagemCanal(
                mensagem_id=mensagem.mensagem_id,
                duplicada=False,
                outbound_id=None,
                estado=runtime_atual.resultado.estado.value,
                handoff=(
                    runtime_atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
                ),
            )
        try:
            outbound_id = adapter.enviar_whatsapp(
                destinatario=mensagem.remetente,
                texto=runtime_atual.resultado.mensagem,
                idempotency_key=f"reply:{mensagem.mensagem_id}",
            )
        except ErroProvedorExterno:
            # Nunca silêncio (Fase A, regressão de cliente fictício): falha de
            # envio NÃO derruba para handoff-silêncio. Mantém o estado
            # operacional, marca o envio como pendente e a próxima
            # mensagem do cliente reenvia a pergunta que não chegou.
            # Silêncio só quando humano assumiu de verdade.
            logger.exception(
                "falha ao enviar resposta WhatsApp tenant=%s unidade=%s "
                "mensagem=%s estado=%s",
                tenant_id,
                unidade_id,
                mensagem.mensagem_id,
                runtime_atual.resultado.estado.value,
            )
            assert origem_envio is not None
            self._registrar_retorno_envio(
                contexto=contexto,
                mensagem=mensagem,
                provedor=adapter.provedor,
                runtime_atual=runtime_atual,
                origem=origem_envio,
                outbound_id=None,
                falha=True,
            )
            return ResultadoMensagemCanal(
                mensagem_id=mensagem.mensagem_id,
                duplicada=False,
                outbound_id=None,
                estado=runtime_atual.resultado.estado.value,
                handoff=(
                    runtime_atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO
                ),
            )

        assert origem_envio is not None
        self._registrar_retorno_envio(
            contexto=contexto,
            mensagem=mensagem,
            provedor=adapter.provedor,
            runtime_atual=runtime_atual,
            origem=origem_envio,
            outbound_id=outbound_id,
            falha=False,
        )
        return ResultadoMensagemCanal(
            mensagem_id=mensagem.mensagem_id,
            duplicada=False,
            outbound_id=outbound_id,
            estado=runtime_atual.resultado.estado.value,
            handoff=runtime_atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO,
        )
