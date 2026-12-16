"""Parsing estrito das respostas estruturadas do Assistente de Atendimento V1."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from core.pagamentos.modelos import MetodoPagamento

from .atendimento_modelos import (
    IntencaoAtendimento,
    ItemIntencaoAtendimento,
    ModalidadePedidoAtendimento,
)
from .erros import ErroAssistenteAtendimento

_CHAVES_RAIZ = frozenset(
    {
        "cliente_nome",
        "itens",
        "resposta_cliente",
        "modalidade",
        "endereco_texto",
    }
)
_CHAVES_ITEM = frozenset({"nome_produto", "quantidade"})
# Campos opcionais já coletados na conversa (modelo propõe, domínio valida).
_CHAVES_OPCIONAIS = frozenset({"pagamento", "troco_para"})
_PAGAMENTOS_ACEITOS = frozenset(
    {
        MetodoPagamento.PIX,
        MetodoPagamento.CARTAO_CREDITO,
        MetodoPagamento.CARTAO_DEBITO,
        MetodoPagamento.DINHEIRO,
        MetodoPagamento.PAGAMENTO_NA_ENTREGA,
    }
)


def _objeto(valor: Any, codigo: str) -> dict[str, Any]:
    if not isinstance(valor, dict):
        raise ErroAssistenteAtendimento(codigo)
    return valor


def parse_intencao_atendimento(raw: str) -> IntencaoAtendimento:
    """Aceita somente JSON puro e o contrato exato; não corrige nem inventa campos."""

    texto = raw.strip()
    if not texto.startswith("{") or not texto.endswith("}"):
        raise ErroAssistenteAtendimento(
            "schema_atendimento_invalido",
            "resposta deve ser JSON puro",
        )

    try:
        payload = _objeto(json.loads(texto), "schema_atendimento_invalido")
    except (json.JSONDecodeError, TypeError) as exc:
        raise ErroAssistenteAtendimento("schema_atendimento_invalido") from exc

    chaves = frozenset(payload)
    if not _CHAVES_RAIZ <= chaves or not chaves <= _CHAVES_RAIZ | _CHAVES_OPCIONAIS:
        raise ErroAssistenteAtendimento(
            "schema_atendimento_invalido",
            "campos raiz divergentes",
        )

    cliente_nome = payload["cliente_nome"]
    resposta = payload["resposta_cliente"]
    itens_raw = payload["itens"]
    modalidade_raw = payload["modalidade"]
    endereco_raw = payload["endereco_texto"]

    if not isinstance(cliente_nome, str) or not isinstance(resposta, str):
        raise ErroAssistenteAtendimento("schema_atendimento_invalido")
    if not isinstance(modalidade_raw, str):
        raise ErroAssistenteAtendimento("modalidade_atendimento_invalida")
    if endereco_raw is not None and not isinstance(endereco_raw, str):
        raise ErroAssistenteAtendimento("endereco_atendimento_invalido")

    try:
        modalidade = ModalidadePedidoAtendimento(modalidade_raw.strip().casefold())
    except ValueError as exc:
        raise ErroAssistenteAtendimento("modalidade_atendimento_invalida") from exc

    # Lista vazia é intenção válida (saudação/sem item): o serviço responde
    # acolhendo e apresentando o cardápio, sem handoff.
    if not isinstance(itens_raw, list):
        raise ErroAssistenteAtendimento("carrinho_vazio")

    itens: list[ItemIntencaoAtendimento] = []

    for bruto in itens_raw:
        item = _objeto(bruto, "schema_item_atendimento_invalido")
        if frozenset(item) != _CHAVES_ITEM:
            raise ErroAssistenteAtendimento("schema_item_atendimento_invalido")

        nome = item["nome_produto"]
        quantidade = item["quantidade"]
        if (
            not isinstance(nome, str)
            or isinstance(quantidade, bool)
            or not isinstance(quantidade, int)
        ):
            raise ErroAssistenteAtendimento("schema_item_atendimento_invalido")

        try:
            itens.append(
                ItemIntencaoAtendimento(
                    nome_produto=nome,
                    quantidade=quantidade,
                )
            )
        except ValueError as exc:
            raise ErroAssistenteAtendimento(
                "schema_item_atendimento_invalido"
            ) from exc

    pagamento = None
    pagamento_raw = payload.get("pagamento")
    if pagamento_raw is not None:
        if not isinstance(pagamento_raw, str):
            raise ErroAssistenteAtendimento("pagamento_atendimento_invalido")
        try:
            pagamento = MetodoPagamento(pagamento_raw.strip().casefold())
        except ValueError as exc:
            raise ErroAssistenteAtendimento(
                "pagamento_atendimento_invalido"
            ) from exc
        if pagamento not in _PAGAMENTOS_ACEITOS:
            raise ErroAssistenteAtendimento("pagamento_atendimento_invalido")

    troco_para = None
    troco_raw = payload.get("troco_para")
    if troco_raw is not None:
        if isinstance(troco_raw, bool) or not isinstance(troco_raw, (int, float, str)):
            raise ErroAssistenteAtendimento("valor_para_troco_invalido")
        try:
            troco_para = Decimal(str(troco_raw).replace(",", "."))
        except InvalidOperation as exc:
            raise ErroAssistenteAtendimento("valor_para_troco_invalido") from exc

    try:
        return IntencaoAtendimento(
            cliente_nome=cliente_nome,
            itens=tuple(itens),
            resposta_cliente=resposta,
            modalidade=modalidade,
            endereco_texto=endereco_raw,
            pagamento=pagamento,
            troco_para=troco_para,
        )
    except ValueError as exc:
        raise ErroAssistenteAtendimento("schema_atendimento_invalido") from exc
