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
from core.assistente_atendimento.erros import ErroAssistenteAtendimento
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
                if resultado.sugestao is not None else None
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
        for termo in ("cartão agora", "cartao agora", "pagar pelo link",
                      "link de pagamento", "link seguro", "pagar online",
                      "pagar agora")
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
        for termo in ("na entrega", "na retirada", "pagar na entrega",
                      "pago na entrega", "pagamento na entrega",
                      "quando chegar", "na hora da entrega")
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
        for termo in ("tentar de novo", "tenta de novo", "gerar de novo",
                      "nova cobrança", "nova cobranca", "reenvia",
                      "manda de novo", "outra cobrança", "outra cobranca")
    )


def _ja_paguei(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().strip().split())
    return any(
        termo in normalizado
        for termo in ("já paguei", "ja paguei", "paguei", "pagamento feito",
                      "fiz o pix", "pix feito", "comprovante")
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


def _numero_imovel(texto: str) -> str | None:
    """Número da casa explícito: 'número 53', 'nº 53' ou CEP + ', 53'.

    Nunca presume: dígito solto pode ser opção do cardápio.
    """
    match = re.search(
        r"\bn(?:[uú]mero|[º°.])\s*(\d{1,6})\b", texto, flags=re.IGNORECASE
    )
    if match:
        return match.group(1)
    match = re.search(
        r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)\s*[,;]\s*(\d{1,6})\s*$",
        texto,
    )
    return match.group(1) if match else None


def _tentativa_cep(texto: str) -> str | None:
    """Sequência de dígitos que parece tentativa de CEP (7–11 dígitos).

    CEP válido tem 8; 9 dígitos (transcrição real 16/12/2026:
    "080553090") não casa em _cep e, sem explicação, a atendente
    repetia "Só falta o CEP" em loop. Nunca truncar/adivinhar qual
    dígito sobra — quem corrige é o cliente.
    """
    for sequencia in re.findall(r"(?<!\d)\d(?:[\s-]?\d)+(?!\d)", texto):
        digitos = re.sub(r"\D", "", sequencia)
        if 7 <= len(digitos) <= 11:
            return digitos
    return None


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
        partes = [(
            "Pagamento confirmado ✅ Seu pedido está "
            f"{rotulo(snapshot.pedido_status)}."
        )]
    elif snapshot.pagamento_status == "pendente" and (
        snapshot.pedido_status == "aguardando_confirmacao"
    ):
        partes = [(
            "Seu pedido está aguardando a confirmação do pagamento. "
            "Assim que o banco confirmar, ele entra na cozinha e eu "
            "te aviso por aqui."
        )]
    else:
        partes = [f"Seu pedido está {rotulo(snapshot.pedido_status)}."]
        if snapshot.pagamento_status is not None:
            detalhe_forma = (
                f" ({snapshot.pagamento_forma})"
                if snapshot.pagamento_forma
                else ""
            )
            troco = (
                f", troco para R$ {Decimal(snapshot.pagamento_troco_para):.2f}"
                if snapshot.pagamento_troco_para
                else ""
            )
            partes.append(
                f"Pagamento: {rotulo(snapshot.pagamento_status)}"
                f"{detalhe_forma}{troco}."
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
    return any(f in normalizado for f in (
        "cadê meu pedido", "cade meu pedido", "onde está meu pedido",
        "onde esta meu pedido", "status do pedido", "meu pedido já",
        "meu pedido ja", "já saiu", "ja saiu",
    ))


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
    valor = next(
        (v for k, v in runtime.resultado.auditoria if k == chave), "0"
    )
    try:
        return int(valor)
    except (TypeError, ValueError):
        return 0


def _com_tentativa(
    runtime: ResultadoRuntimeAssistente, chave: str, mensagem: str
) -> ResultadoRuntimeAssistente:
    auditoria = tuple(
        (k, v) for k, v in runtime.resultado.auditoria if k != chave
    ) + ((chave, str(_tentativas(runtime, chave) + 1)),)
    return ResultadoRuntimeAssistente(
        contexto=runtime.contexto,
        resultado=replace(
            runtime.resultado, mensagem=mensagem, auditoria=auditoria
        ),
    )


_TERMOS_ENDERECO = (
    "rua ", "avenida", "av.", "av ", "estrada", "travessa", "alameda",
    "rodovia", "praça", "praca",
)


def _extrair_dados(texto: str) -> dict[str, object]:
    """Dados úteis informados em qualquer estado (não descartar)."""
    normalizado = texto.casefold()
    modalidade = _modalidade(texto)
    endereco = None
    # P2 (16/12/2026): CEP isolado não é endereço — não pode substituir
    # o endereço já guardado na cotação. Só vira endereço texto com
    # termo de endereço (rua/avenida/...) ou conteúdo além do CEP.
    sem_cep = re.sub(r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)", " ", texto)
    tem_conteudo = len(re.findall(r"[A-Za-zÀ-ÿ]{2,}", sem_cep)) >= 2
    if any(termo in normalizado for termo in _TERMOS_ENDERECO) or (
        _cep(texto) is not None and tem_conteudo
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

    def _link_cardapio_publico(
        self, *, tenant_id: str, unidade_id: str
    ) -> str | None:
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
            or (
                "opções do nosso cardápio" not in runtime.resultado.mensagem
                and "Responda com o número da opção"
                not in runtime.resultado.mensagem
            )
        ):
            return runtime
        link = self._link_cardapio_publico(
            tenant_id=tenant_id, unidade_id=unidade_id
        )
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
        return identidade.nome_publico if identidade is not None else "Assistente de Atendimento"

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
            pagamento_status=(
                str(pagamento.status) if pagamento is not None else None
            ),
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
                        idempotency_key=(
                            f"status:{pedido_id}:{fingerprint[:24]}"
                        ),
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
                    (
                        f"{mensagem_contexto} "
                        if mensagem_contexto is not None
                        else ""
                    )
                    + "Encaminhei este atendimento para uma pessoa da equipe. "
                    "Não vou inventar uma resposta operacional."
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

    def _avancar(
        self,
        *,
        runtime: ResultadoRuntimeAssistente,
        texto: str,
        recipient: str,
        mensagem_id: str,
        nome_publico: str = "atendente virtual",
        contexto_solicitante: ContextoExecucao | None = None,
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
                    resultado=replace(runtime.resultado, mensagem=(
                        "Ainda não tenho um pedido confirmado nesta conversa. "
                        + runtime.resultado.mensagem)),
                )
            db = self._session_factory()
            try:
                snapshot = self.consultar_status(
                    session=db, contexto=runtime.contexto.contexto_execucao,
                    pedido_id=checkout.pedido_id,
                    pagamento_id=checkout.pagamento_id)
            finally:
                db.close()
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(runtime.resultado,
                    mensagem=_mensagem_snapshot(snapshot)))
        if estado is EstadoAtendimento.CHECKOUT_REGISTRADO and not _pede_humano(texto):
            # Pedido novo na mesma conversa: recomeça sem reperguntar cadastro.
            return self._runtime.interpretar_texto(
                contexto_solicitante=contexto_solicitante or runtime.contexto.contexto_execucao,
                conversa_id=runtime.contexto.conversa_id,
                mensagem_id=mensagem_id, identificador_cliente=recipient,
                mensagem=texto, nome_publico=nome_publico)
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
                contexto_solicitante=contexto_solicitante or runtime.contexto.contexto_execucao,
                conversa_id=runtime.contexto.conversa_id,
                mensagem_id=mensagem_id,
                identificador_cliente=recipient,
                mensagem=mensagem,
                nome_publico=nome_publico,
                contexto_conversa=contexto_conversa,
            )
            anterior = dict(runtime.resultado.auditoria).get("esclarecimento")
            atual = dict(novo.resultado.auditoria).get("esclarecimento")
            if (
                anterior in {"produto_ambiguo", "produto_nao_encontrado"}
                and atual in {"produto_ambiguo", "produto_nao_encontrado"}
            ):
                return self._handoff_resultado(
                    runtime=novo,
                    motivo="produto_nao_resolvido_apos_esclarecimento",
                )
            return novo

        if estado is EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA:
            resposta = " ".join(re.sub(r"[,.!?]+", " ", texto.casefold()).split())
            if resposta in {"não", "nao", "não obrigado", "nao obrigado", "dispenso",
                           "sem adicional", "sem complementos", "pode seguir sem",
                           "não quero", "nao quero", "só isso", "so isso",
                           "apenas isso", "pode seguir", "pode continuar",
                           "quero finalizar", "sem mais nada"}:
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime, aceitar=False,
                )
            if resposta in {"sim", "sim por favor", "pode adicionar", "adiciona",
                           "quero sim", "aceito", "pode incluir", "inclua",
                           "pode colocar", "sim coloca", "sim quero", "coloca"}:
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime, aceitar=True,
                )
            # Cliente seguiu com dados do pedido: aproveitar e não insistir
            # na oferta (recusa implícita), sem perder o que foi informado.
            runtime, dados = self._aplicar_extraidos(runtime, texto)
            if _tem_dado_util(dados):
                return self._runtime.responder_oferta(
                    runtime_anterior=runtime, aceitar=False,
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
                        anotado
                        + "Para concluir, posso registrar seu contato "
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
                    if carrinho.modalidade
                    is not ModalidadePedidoAtendimento.INDEFINIDA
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
            if (modalidade is ModalidadePedidoAtendimento.ENTREGA
                and cc is not None and cc.possui_endereco_salvo
                and carrinho_def is not None
                and not carrinho_def.endereco_solicitado
                and carrinho_def.entrega is None):
                definido = ResultadoRuntimeAssistente(
                    contexto=definido.contexto,
                    resultado=replace(definido.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA,
                        mensagem=("Entrega no seu endereço salvo?\n"
                            "1. Sim, usar o endereço salvo\n"
                            "2. Outro endereço (me passa rua, número, bairro e CEP)"),
                        auditoria=(*definido.resultado.auditoria,
                            ("endereco_salvo_ofertado", "1"))))
            return definido

        if estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA:
            normalizado = texto.casefold()
            if "endereço salvo" in normalizado or "endereco salvo" in normalizado or (
                dict(runtime.resultado.auditoria).get("endereco_salvo_ofertado") == "1"
                and (_afirmativo(texto) or _numero_escolha(texto) == 1)
            ):
                try:
                    return self._runtime.usar_ultimo_endereco_salvo(
                        runtime_anterior=runtime)
                except (
                    ErroAssistenteAtendimento,
                    LookupError,
                    ValueError,
                ):
                    return ResultadoRuntimeAssistente(
                        contexto=runtime.contexto,
                        resultado=replace(runtime.resultado, mensagem=(
                            "Não achei um endereço salvo válido. Me passa o "
                            "endereço completo com CEP (rua, número, bairro e CEP).")))
            carrinho_anterior = runtime.resultado.carrinho
            endereco_anterior = (
                carrinho_anterior.endereco_solicitado
                if carrinho_anterior else None
            )
            runtime, dados = self._aplicar_extraidos(runtime, texto)
            carrinho = runtime.resultado.carrinho
            ceps_distintos = _ceps_distintos(texto)
            if len(ceps_distintos) > 1:
                # Dois CEPs distintos: pedir esclarecimento, nunca
                # cotar com o primeiro (P2 Codex na PR #288). O
                # endereço dito junto fica anotado sem os CEPs, para
                # o CEP esclarecido cotar sem reperguntar a rua.
                endereco_sem_ceps = None
                if dados["endereco_texto"]:
                    limpo = re.sub(
                        r"(?<!\d)\d{5}[-\s]?\d{3}(?!\d)", " ",
                        str(dados["endereco_texto"]),
                    )
                    limpo = " ".join(limpo.split()).strip(" ,;-")
                    limpo = re.sub(r"\s+ou$", "", limpo).strip(" ,;-")
                    if len(re.findall(r"[A-Za-zÀ-ÿ]{2,}", limpo)) >= 2:
                        endereco_sem_ceps = limpo
                endereco_anotado = endereco_sem_ceps or endereco_anterior
                if carrinho is not None:
                    carrinho = replace(
                        carrinho, endereco_solicitado=endereco_anotado
                    )
                formatados = " e ".join(
                    f"{cep[:5]}-{cep[5:]}" for cep in ceps_distintos
                )
                prefixo = (
                    f"Anotei o endereço: {endereco_anotado}. "
                    if endereco_anotado else ""
                )
                auditoria = tuple(
                    (k, v)
                    for k, v in runtime.resultado.auditoria
                    if k not in {"cep_anotado", "cep_ambiguo"}
                ) + (("cep_ambiguo", ",".join(ceps_distintos)),)
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        carrinho=carrinho,
                        mensagem=(
                            f"{prefixo}Você me passou dois CEPs: "
                            f"{formatados}. Qual é o CEP certo do "
                            "endereço de entrega? Me manda só ele que "
                            "eu calculo a taxa."
                        ),
                        auditoria=auditoria,
                    ),
                )
            # Endereço dito nesta mensagem é correção e sobrescreve o
            # guardado: aplicar_dados_coletados só preenche vazio, então
            # o endereço que falhou na validação sobrevivia no carrinho
            # e o CEP isolado seguinte recotava a rua errada (Gorete,
            # 16/12/2026: "Rua teste 123" + CEP novo em loop).
            if dados["endereco_texto"] and carrinho is not None:
                carrinho = replace(
                    carrinho,
                    endereco_solicitado=" ".join(
                        str(dados["endereco_texto"]).split()
                    ),
                )
                runtime = ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(runtime.resultado, carrinho=carrinho),
                )
            cep = _cep(texto) or dict(runtime.resultado.auditoria).get(
                "cep_anotado"
            ) or (
                _cep(carrinho.endereco_solicitado)
                if carrinho is not None and carrinho.endereco_solicitado
                else None
            )
            if cep is None:
                tentativa = _tentativa_cep(texto)
                if tentativa is not None and len(tentativa) == 8:
                    # 8 dígitos com agrupamento fora do 00000-000
                    # (ex.: "0805-5309"): é o CEP, sem adivinhar nada.
                    cep = tentativa
            if cep is None:
                tentativa = _tentativa_cep(texto)
                endereco_anotado = (
                    carrinho.endereco_solicitado if carrinho else None
                )
                if tentativa is not None:
                    # CEP tentado com tamanho errado: explicar em vez
                    # de repetir a mesma pergunta (loop 16/12/2026).
                    prefixo = (
                        f"Anotei o endereço: {endereco_anotado}. "
                        if endereco_anotado else ""
                    )
                    mensagem = (
                        f"{prefixo}Esse CEP veio com "
                        f"{len(tentativa)} dígitos — o CEP tem 8 dígitos, "
                        "no formato 00000-000. Confere e me manda só o "
                        "CEP de novo para eu calcular a taxa de entrega?"
                    )
                elif endereco_anotado:
                    mensagem = (
                        f"Anotei o endereço: {endereco_anotado}. "
                        "Só falta o CEP para eu calcular a taxa de "
                        "entrega. Qual é o CEP?"
                    )
                else:
                    mensagem = (
                        "Para entrega, me passa o endereço completo com "
                        "CEP (rua, número, bairro e CEP) para eu calcular "
                        "a taxa."
                    )
                auditoria = runtime.resultado.auditoria
                if tentativa is not None:
                    auditoria = (*auditoria,
                                 ("cep_invalido_digitos", str(len(tentativa))))
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(runtime.resultado, mensagem=mensagem,
                                      auditoria=auditoria),
                )
            # P2: endereço guardado vence CEP isolado; sem endereço
            # nenhum, pede o endereço em vez de cotar só com o CEP.
            endereco_texto = dados["endereco_texto"] or (
                carrinho.endereco_solicitado if carrinho else None
            )
            if endereco_texto and len(
                re.findall(r"[A-Za-zÀ-ÿ]{2,}", str(endereco_texto))
            ) < 2:
                # Guardado só com CEP (estado legado) não é endereço.
                endereco_texto = None
            if not endereco_texto and _numero_imovel(texto):
                # CEP + número da casa: o Maps resolve rua/bairro
                # (Fabio, 16/12/2026: "07794080 número 53"). A cotação
                # valida CEP, número, rua e bairro geocodificados e
                # falha fechado pedindo endereço completo se não achar.
                endereco_texto = (
                    f"{cep[:5]}-{cep[5:]}, número {_numero_imovel(texto)}"
                )
            if not endereco_texto:
                # CEP isolado fica anotado no estado: a próxima
                # mensagem com rua/número/bairro cota sem reperguntar
                # o CEP (antes ele era descartado e a pergunta voltava).
                auditoria = tuple(
                    (k, v)
                    for k, v in runtime.resultado.auditoria
                    if k != "cep_anotado"
                ) + (("cep_anotado", cep),)
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        mensagem=(
                            f"Anotei o CEP {cep}. Agora me passa o "
                            "endereço completo (rua, número e bairro) "
                            "ou só o número da casa que eu localizo "
                            "pelo CEP para calcular a taxa de entrega."
                        ),
                        auditoria=auditoria,
                    ),
                )
            # Endereço guardado de mensagem anterior pode trazer dois
            # CEPs: com o CEP já esclarecido nesta mensagem, o outro
            # sai do texto para a geocodificação não ficar ambígua.
            for outro in _ceps_distintos(str(endereco_texto)):
                if outro != cep:
                    endereco_texto = re.sub(
                        rf"(?<!\d){outro[:5]}[-\s]?{outro[5:]}(?!\d)",
                        " ",
                        str(endereco_texto),
                    )
            endereco_texto = " ".join(str(endereco_texto).split()).strip(
                " ,;-"
            )
            endereco_texto = re.sub(
                r"\s+ou$", "", str(endereco_texto)
            ).strip(" ,;-")
            if cep not in re.sub(r"\D", "", str(endereco_texto)):
                endereco_texto = f"{endereco_texto} CEP {cep}"
            # Persistir endereço completo + CEP antes de cotar: se a
            # cotação exigir cadastro do cliente, o registro recota a
            # partir do estado salvo sem reperguntar o CEP.
            if carrinho is not None:
                runtime = ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        carrinho=replace(
                            carrinho,
                            endereco_solicitado=str(endereco_texto),
                        ),
                        auditoria=tuple(
                            (k, v)
                            for k, v in runtime.resultado.auditoria
                            if k != "cep_anotado"
                        ),
                    ),
                )
            try:
                return self._runtime.cotar_entrega(
                    runtime_anterior=runtime,
                    endereco_texto=str(endereco_texto),
                    cep=cep,
                )
            except (
                ErroDelivery,
                ErroAssistenteAtendimento,
                LookupError,
                ValueError,
            ) as exc:
                codigo = getattr(exc, "codigo", None) or str(exc)
                limpar_endereco = True
                if codigo == "cliente_novo_exige_cadastro_antes_da_cotacao":
                    # Endereço válido, falta cadastro: manter o
                    # endereço anotado e pedir o registro do contato.
                    mensagem = (
                        "Anotei o endereço. Para concluir, posso "
                        "registrar seu contato nesta loja? Responda sim "
                        "para continuar ou peça um atendente.")
                    estado_novo = EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE
                    limpar_endereco = False
                elif codigo in {"fora_da_area_de_entrega", "fora_do_alcance_entrega"}:
                    mensagem = (
                        "Esse endereço fica fora da nossa área de entrega. "
                        "Você prefere:\n1. Retirada na loja\n"
                        "2. Informar outro endereço\n"
                        "Responda com o número ou o nome da opção.")
                    estado_novo = EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
                else:
                    mensagem = (
                        "Não consegui validar esse endereço agora. "
                        "Me manda o endereço completo numa mensagem só "
                        "(rua, número, bairro e CEP) que eu tento de "
                        "novo. Se preferir, responda retirada.")
                    estado_novo = EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
                resultado_novo = runtime.resultado
                if resultado_novo.carrinho is not None:
                    # Endereço que falhou não fica guardado: CEP isolado
                    # seguinte anota o CEP e pede rua/número/bairro, em
                    # vez de recotar a rua inválida ou reperguntar CEP.
                    atualizacoes: dict[str, object] = {}
                    if limpar_endereco:
                        atualizacoes["endereco_solicitado"] = None
                        atualizacoes["entrega"] = None
                    if estado_novo is (
                        EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
                    ):
                        atualizacoes["modalidade"] = (
                            ModalidadePedidoAtendimento.INDEFINIDA
                        )
                        atualizacoes["entrega"] = None
                    if atualizacoes:
                        resultado_novo = replace(
                            resultado_novo,
                            carrinho=replace(
                                resultado_novo.carrinho, **atualizacoes
                            ),
                        )
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(resultado_novo, estado=estado_novo,
                        mensagem=mensagem,
                        auditoria=(*runtime.resultado.auditoria,
                            ("cotacao_entrega", codigo or "erro"))))

        if estado is EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR:
            escolha = _escolha_pagamento_texto(texto)
            if escolha == OPCAO_NA_ENTREGA:
                return self._runtime.escolher_opcao_pagamento(
                    runtime_anterior=runtime, opcao=OPCAO_NA_ENTREGA
                )
            carrinho = runtime.resultado.carrinho
            nome_conhecido = (
                (carrinho.cliente_nome if carrinho else None)
                or runtime.contexto.cliente.nome
            )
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
                    opcoes_pagamento_iniciais(
                        self._runtime.opcoes_pagamento(runtime)
                    )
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
                    f"{i}. {rotulos[chave]}"
                    for i, chave in enumerate(chaves, start=1)
                )
                pergunta = (
                    "Não entendi a forma de pagamento. Como você "
                    f"prefere pagar?\n{lista}\n"
                    "Responda com o número ou o nome."
                )
            return _com_tentativa(
                runtime, "tentativas_pagamento", pergunta
            )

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
                        and troco_novo
                        != carrinho.pagamento.valor_para_troco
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
                                        "momento. "
                                        + runtime.resultado.mensagem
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
                            "Nada foi confirmado ainda. "
                            + runtime.resultado.mensagem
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
            if (
                verificado.resultado.estado
                is EstadoAtendimento.CHECKOUT_REGISTRADO
            ):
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
                                    ",".join(
                                        opcoes_pagamento_na_entrega()
                                    ),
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
                    and status_auditoria
                    not in {"expirado", "recusado", "cancelado"}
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
                and dict(verificado.resultado.auditoria).get(
                    "troca_forma_pendente"
                )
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
                audit_id=str(uuid5(NAMESPACE_URL, f"audit:{contexto.correlation_id}:{resultado}")),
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
                metadata=(("estado", estado), ("canal", "whatsapp"), ("provedor", provedor)),
            )
        )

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
            if existente is not None and existente.ultimo_inbound_id == mensagem.mensagem_id:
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
                # Handoff parado há 2h+ reabre: próxima mensagem começa
                # atendimento novo com a IA em vez de silêncio eterno.
                atualizado_em = existente.atualizado_em
                if atualizado_em is not None and atualizado_em.tzinfo is None:
                    atualizado_em = atualizado_em.replace(tzinfo=timezone.utc)
                if (
                    previous.resultado.estado
                    is EstadoAtendimento.HANDOFF_HUMANO
                    and atualizado_em is not None
                    and datetime.now(timezone.utc) - atualizado_em
                    >= timedelta(hours=2)
                ):
                    # Retoma do salvo (Fase B): não repergunta o que já tem.
                    carrinho_old = previous.resultado.carrinho
                    if previous.resultado.checkout is not None:
                        estado_old = EstadoAtendimento.CHECKOUT_REGISTRADO
                    elif carrinho_old is None or not carrinho_old.itens:
                        estado_old = EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO
                    elif carrinho_old.modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
                        estado_old = EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
                    elif (carrinho_old.modalidade is ModalidadePedidoAtendimento.ENTREGA
                          and carrinho_old.entrega is None):
                        estado_old = EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
                    elif carrinho_old.pagamento is None:
                        estado_old = EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO
                    else:
                        estado_old = EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE
                    previous = ResultadoRuntimeAssistente(
                        contexto=previous.contexto,
                        resultado=replace(previous.resultado, estado=estado_old,
                            handoff_motivo=None))
        finally:
            db.close()

        # Nunca silêncio (Fase A): se o envio anterior falhou, a pergunta
        # pendente guardada no estado é reenviada nesta mensagem.
        envio_pendente = (
            previous is not None
            and dict(previous.resultado.auditoria).get("envio_pendente")
            == "1"
        )
        mensagem_pendente = (
            previous.resultado.mensagem.strip() if envio_pendente else ""
        )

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
                )
        elif mensagem.tipo == "audio":
            if (
                previous is not None
                and previous.resultado.estado
                is EstadoAtendimento.HANDOFF_HUMANO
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
                            audio=audio, mime_type=mime_type,
                            nome_publico=nome_publico,
                        )
                    else:
                        texto = self._runtime.transcrever_audio(
                            contexto_solicitante=contexto,
                            mensagem_id=mensagem.mensagem_id,
                            audio=audio, mime_type=mime_type,
                        )
                        if not (texto or "").strip():
                            raise ValueError("transcricao_audio_vazia")
                        runtime_atual = self._avancar(
                            runtime=previous, texto=texto,
                            recipient=mensagem.remetente,
                            mensagem_id=mensagem.mensagem_id,
                            nome_publico=nome_publico,
                            contexto_solicitante=contexto,
                        )
                except Exception:  # noqa: BLE001 - áudio nunca cala
                    # Áudio incompreensível nunca cala nem vira handoff direto.
                    base = previous or _runtime_inicial_sem_ia(
                        contexto=contexto, conversa_id=conversa_id, mensagem="")
                    runtime_atual = ResultadoRuntimeAssistente(
                        contexto=base.contexto,
                        resultado=replace(base.resultado, mensagem=(
                            "Não consegui entender o áudio. Pode repetir ou "
                            "escrever seu pedido? Se preferir, peça o link do "
                            "cardápio que eu mando.")))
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

        # Link em toda saudação com cardápio numerado, inclusive
        # cliente retornando (conversa já existia): antes só conversa
        # nova ganhava link e a prova de 16/12/2026 veio sem.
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
                if db.get(
                    InboxEventoORM,
                    (tenant_id, unidade_id, str(envelope.idempotency_key)),
                ) is None:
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
                    runtime_atual.resultado.estado
                    is EstadoAtendimento.HANDOFF_HUMANO
                ),
            )
        try:
            outbound_id = adapter.enviar_whatsapp(
                destinatario=mensagem.remetente,
                texto=runtime_atual.resultado.mensagem,
                idempotency_key=f"reply:{mensagem.mensagem_id}",
            )
        except ErroProvedorExterno:
            # Nunca silêncio (Fase A, regressão Gorete 01:19): falha de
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
            falhas = _tentativas(runtime_atual, "falhas_envio") + 1
            pendente_runtime = ResultadoRuntimeAssistente(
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
            db = self._session_factory()
            uow = UnitOfWorkV1.adotar_session(db)
            try:
                store = EncryptedSQLAlchemyChannelStateStore(db)
                atual = store.obter(
                    contexto=contexto,
                    canal="whatsapp",
                    recipient=mensagem.remetente,
                )
                if atual is not None:
                    store.salvar(
                        contexto=contexto,
                        canal="whatsapp",
                        recipient=mensagem.remetente,
                        conversa_id=atual.conversa_id,
                        estado=runtime_atual.resultado.estado.value,
                        state=_serializar_runtime(pendente_runtime),
                        pedido_id=atual.pedido_id,
                        pagamento_id=atual.pagamento_id,
                        entrega_id=atual.entrega_id,
                        ultimo_inbound_id=atual.ultimo_inbound_id,
                        ultimo_outbound_id=atual.ultimo_outbound_id,
                        ultimo_status_hash=atual.ultimo_status_hash,
                        versao_esperada=atual.versao,
                    )
                self._auditar(
                    session=db,
                    contexto=contexto,
                    mensagem_id=mensagem.mensagem_id,
                    resultado="falha_envio_reenvio_pendente",
                    estado=runtime_atual.resultado.estado.value,
                    provedor=adapter.provedor,
                )
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            finally:
                db.close()
            return ResultadoMensagemCanal(
                mensagem_id=mensagem.mensagem_id,
                duplicada=False,
                outbound_id=None,
                estado=runtime_atual.resultado.estado.value,
                handoff=(
                    runtime_atual.resultado.estado
                    is EstadoAtendimento.HANDOFF_HUMANO
                ),
            )

        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            store = EncryptedSQLAlchemyChannelStateStore(db)
            store.registrar_outbound(
                contexto=contexto,
                canal="whatsapp",
                recipient=mensagem.remetente,
                outbound_id=outbound_id,
            )
            self._auditar(
                session=db,
                contexto=contexto,
                mensagem_id=mensagem.mensagem_id,
                resultado="resposta_enviada",
                estado=runtime_atual.resultado.estado.value,
                provedor=adapter.provedor,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()
        return ResultadoMensagemCanal(
            mensagem_id=mensagem.mensagem_id,
            duplicada=False,
            outbound_id=outbound_id,
            estado=runtime_atual.resultado.estado.value,
            handoff=runtime_atual.resultado.estado is EstadoAtendimento.HANDOFF_HUMANO,
        )
