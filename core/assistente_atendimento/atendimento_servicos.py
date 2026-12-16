"""Orquestração determinística do Agente Inteligente de Atendimento V1.

A IA interpreta linguagem; este serviço valida contexto, catálogo, cliente,
confirmação e autorização de efeitos. Nenhum dado comercial é inventado aqui.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable
from dataclasses import replace
from decimal import Decimal

from core.dominio.enums import PagamentoStatus
from core.pagamentos.modelos import MetodoPagamento

from .atendimento_adapters import PortaCheckoutAssistente, PortaHandoffAssistente
from .atendimento_modelos import (
    CarrinhoAtendimento,
    CotacaoEntregaAtendimento,
    EstadoAtendimento,
    IntencaoAtendimento,
    ItemCarrinhoAtendimento,
    ModalidadePedidoAtendimento,
    MomentoPagamentoAtendimento,
    OpcoesPagamentoAtendimento,
    PagadorAtendimento,
    PreferenciaPagamentoAtendimento,
    ProdutoCatalogoAtendimento,
    ResultadoAtendimento,
    ResultadoCheckoutAssistente,
    SugestaoProdutoAtendimento,
)
from .atendimento_schemas import parse_intencao_atendimento
from .contexto import ContextoAtendimento, TipoClienteAtendimento
from .entradas import EntradaAtendimento
from .erros import ErroAssistenteAtendimento


def _normalizar_nome(valor: str) -> str:
    return " ".join(valor.casefold().strip().split())


# Conectivos ignorados ao comparar o pedido com o cardápio: "pizza de
# mussarela" e "Pizza Mussarela" têm os mesmos tokens significativos.
_CONECTIVOS = frozenset({"de", "da", "do", "das", "dos", "com", "e", "a", "o"})


def _tokens_produto(valor: str) -> frozenset[str]:
    texto = "".join(
        ch
        for ch in unicodedata.normalize("NFKD", valor.casefold())
        if not unicodedata.combining(ch)
    )
    tokens = "".join(ch if ch.isalnum() else " " for ch in texto).split()
    return frozenset(t for t in tokens if t not in _CONECTIVOS)


def _resolver_produto(
    solicitado: str,
    catalogo_unidade: tuple[ProdutoCatalogoAtendimento, ...],
) -> tuple[ProdutoCatalogoAtendimento | None, tuple[ProdutoCatalogoAtendimento, ...]]:
    """Resolve o item pedido sem inventar: exato, variação natural ou candidatos.

    Retorna (produto, ()) quando há exatamente 1 candidato claro;
    (None, candidatos) quando é ambíguo (vários) ou inexistente (nenhum).
    """
    nome = _normalizar_nome(solicitado)
    exatos = [p for p in catalogo_unidade if _normalizar_nome(p.nome) == nome]
    if len(exatos) == 1:
        return exatos[0], ()
    if len(exatos) > 1:
        return None, tuple(exatos)
    tokens = _tokens_produto(solicitado)
    if not tokens:
        return None, ()
    candidatos = tuple(
        p
        for p in catalogo_unidade
        if tokens <= _tokens_produto(p.nome) or _tokens_produto(p.nome) <= tokens
    )
    if len(candidatos) == 1:
        return candidatos[0], ()
    return None, candidatos


def _lista_opcoes(produtos: tuple[ProdutoCatalogoAtendimento, ...]) -> str:
    exibidos = produtos[:10]
    linhas = [
        f"{indice}. {p.nome} | R$ {p.preco:.2f}"
        for indice, p in enumerate(exibidos, start=1)
    ]
    if len(produtos) > len(exibidos):
        linhas.append("... e outras opções do cardápio")
    return "\n".join(linhas)


def _opcoes_auditoria(
    produtos: tuple[ProdutoCatalogoAtendimento, ...],
) -> tuple[str, str]:
    """Opções numeradas persistidas para resolver a resposta só com o número."""
    return (
        "opcoes_numeradas",
        json.dumps(
            [[p.nome, str(p.preco)] for p in produtos[:10]],
            ensure_ascii=False,
        ),
    )


_ROTULOS_PAGAMENTO = {
    MetodoPagamento.PIX: "Pix",
    MetodoPagamento.CARTAO_CREDITO: "cartão de crédito",
    MetodoPagamento.CARTAO_DEBITO: "cartão de débito",
    MetodoPagamento.DINHEIRO: "dinheiro",
    MetodoPagamento.PAGAMENTO_NA_ENTREGA: "pagamento na entrega",
}

# D4: separar "quando paga" de "como paga". As chaves abaixo são as opções
# numeradas apresentadas ao cliente; a ordem exibida é a desta tupla,
# filtrada pelo que a unidade tem homologado/configurado.
OPCAO_PIX_AGORA = "pix_agora"
OPCAO_CARTAO_AGORA = "cartao_agora"
OPCAO_NA_ENTREGA = "na_entrega"
OPCAO_DINHEIRO = "dinheiro"
OPCAO_MAQUININHA_CREDITO = "maquininha_credito"
OPCAO_MAQUININHA_DEBITO = "maquininha_debito"

_ROTULOS_OPCAO_PAGAMENTO = {
    OPCAO_PIX_AGORA: "Pix agora",
    OPCAO_CARTAO_AGORA: "Cartão agora (link seguro)",
    OPCAO_NA_ENTREGA: "Na entrega/retirada",
    OPCAO_DINHEIRO: "Dinheiro",
    OPCAO_MAQUININHA_CREDITO: "Cartão na maquininha (crédito)",
    OPCAO_MAQUININHA_DEBITO: "Cartão na maquininha (débito)",
}

# chave -> (método, momento); "na_entrega" abre a segunda pergunta.
_PREFERENCIA_DA_OPCAO: dict[
    str, tuple[MetodoPagamento, MomentoPagamentoAtendimento]
] = {
    OPCAO_PIX_AGORA: (MetodoPagamento.PIX, MomentoPagamentoAtendimento.AGORA),
    OPCAO_CARTAO_AGORA: (
        MetodoPagamento.CARTAO_CREDITO,
        MomentoPagamentoAtendimento.AGORA,
    ),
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


def opcoes_pagamento_iniciais(
    opcoes: OpcoesPagamentoAtendimento,
) -> tuple[str, ...]:
    """Primeira pergunta (quando paga), só com o que a unidade cobra."""
    chaves: list[str] = []
    if opcoes.pix_agora_disponivel:
        chaves.append(OPCAO_PIX_AGORA)
    if opcoes.cartao_agora_disponivel:
        chaves.append(OPCAO_CARTAO_AGORA)
    chaves.append(OPCAO_NA_ENTREGA)
    return tuple(chaves)


def opcoes_pagamento_na_entrega() -> tuple[str, ...]:
    """Segunda pergunta (como paga na entrega/retirada)."""
    return (OPCAO_DINHEIRO, OPCAO_MAQUININHA_CREDITO, OPCAO_MAQUININHA_DEBITO)


def _lista_opcoes_pagamento(chaves: tuple[str, ...]) -> str:
    return "\n".join(
        f"{indice}. {_ROTULOS_OPCAO_PAGAMENTO[chave]}"
        for indice, chave in enumerate(chaves, start=1)
    )


def _auditoria_opcoes_pagamento(
    chaves: tuple[str, ...],
) -> tuple[str, str]:
    """Opções numeradas persistidas para resolver a resposta só com o número."""
    return ("opcoes_pagamento", ",".join(chaves))


def _preferencia_coletada(
    *,
    metodo: MetodoPagamento,
    troco_para: Decimal | None,
    momento: MomentoPagamentoAtendimento | None,
    opcoes: OpcoesPagamentoAtendimento,
) -> PreferenciaPagamentoAtendimento | None:
    """Forma dita em texto livre/IA, validada contra o que a unidade cobra.

    Pix dito pelo cliente é Pix agora — sem gateway homologado, não vira
    preferência (a conversa pergunta as opções reais). "Cartão de crédito"
    sem "agora/link" é maquininha na entrega/retirada, uso comum no
    delivery; cartão agora só por escolha explícita nas opções.
    """
    if momento is None:
        momento = (
            MomentoPagamentoAtendimento.AGORA
            if metodo is MetodoPagamento.PIX
            else MomentoPagamentoAtendimento.NA_ENTREGA
        )
    if momento is MomentoPagamentoAtendimento.AGORA:
        if metodo is MetodoPagamento.PIX and not opcoes.pix_agora_disponivel:
            return None
        if (
            metodo is MetodoPagamento.CARTAO_CREDITO
            and not opcoes.cartao_agora_disponivel
        ):
            return None
    try:
        return PreferenciaPagamentoAtendimento(
            metodo=metodo,
            valor_para_troco=(
                troco_para if metodo is MetodoPagamento.DINHEIRO else None
            ),
            momento=momento,
        )
    except ValueError:
        return None


def _resumo_pedido(carrinho: CarrinhoAtendimento) -> str:
    linhas = [
        f"- {item.quantidade}x {item.nome_produto} | R$ {item.subtotal:.2f}"
        for item in carrinho.itens
    ]
    linhas.append(f"Subtotal: R$ {carrinho.subtotal:.2f}")
    if carrinho.entrega is not None:
        linhas.append(f"Taxa de entrega: R$ {carrinho.taxa_entrega:.2f}")
        linhas.append(f"Entrega em: {carrinho.entrega.endereco_formatado}")
        linhas.append(
            "Prazo estimado: "
            f"{carrinho.entrega.sla_minutos} a {carrinho.entrega.sla_maxutos} min"
        )
        linhas.append(f"Entrega em: {carrinho.entrega.endereco_formatado}")
        linhas.append(
            "Prazo estimado: "
            f"{carrinho.entrega.sla_minutos} a {carrinho.entrega.sla_maxutos} min"
        )
    linhas.append(f"Total: R$ {carrinho.total:.2f}")
    return "\n".join(linhas)


def _total_rotulo(carrinho: CarrinhoAtendimento) -> str:
    """Antes da cotação da entrega o valor ainda é subtotal, não total."""
    if (
        carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
        and carrinho.entrega is None
    ):
        return f"subtotal R$ {carrinho.subtotal:.2f} (taxa de entrega a calcular)"
    return f"total R$ {carrinho.total:.2f}"


def _classe_produto(nome: str) -> str | None:
    """Classificação conservadora; nunca inventa itens fora do catálogo."""
    texto = "".join(
        ch for ch in unicodedata.normalize("NFKD", nome.casefold())
        if not unicodedata.combining(ch)
    )
    # Sem verificação de idade, não sugerir álcool automaticamente.
    if any(p in texto for p in ("cerveja", "vinho", "vodka", "whisky", "licor", "chopp", "caipirinha")):
        return None
    if any(p in texto for p in ("refrigerante", "suco", "agua ", "agua mineral", "coca", "guarana", "shake", "bebida")):
        return "bebida"
    if any(p in texto for p in ("batata", "frita", "nugget", "anel de cebola", "porcao", "acompanhamento")):
        return "acompanhamento"
    if any(p in texto for p in ("sobremesa", "brownie", "pudim", "sorvete", "mousse", "brigadeiro")):
        return "sobremesa"
    if any(p in texto for p in ("burger", "hamburg", "x-bacon", "x-salada", "sanduiche", "lanche", "pizza")):
        return "principal"
    return None


def _sugerir_complemento(
    *,
    carrinho: CarrinhoAtendimento,
    catalogo: Iterable[ProdutoCatalogoAtendimento],
) -> SugestaoProdutoAtendimento | None:
    """No máximo uma oferta verificável por pedido; jamais inclui item sem aceite."""
    no_pedido = {item.produto_id for item in carrinho.itens}
    catalogo = tuple(catalogo)
    # Upsell genuíno: apenas variante superior do MESMO item, sem inferir
    # equivalência entre produtos diferentes. Não trocar múltiplas unidades.
    for item in carrinho.itens:
        if item.quantidade != 1 or _classe_produto(item.nome_produto) != "principal":
            continue
        nome_base = _normalizar_nome(item.nome_produto)
        variantes = [
            p for p in catalogo
            if p.ativo and p.tenant_id == carrinho.tenant_id
            and p.unidade_id == carrinho.unidade_id
            and p.produto_id not in no_pedido and p.preco > item.preco_unitario
            and _normalizar_nome(p.nome).startswith(nome_base + " ")
            and any(palavra in _normalizar_nome(p.nome)[len(nome_base):]
                    for palavra in ("duplo", "grande", "premium", "gigante"))
        ]
        if variantes:
            superior = min(variantes, key=lambda p: (p.preco, p.produto_id))
            return SugestaoProdutoAtendimento(
                produto_id=superior.produto_id,
                nome=superior.nome,
                preco=superior.preco,
                tipo="upsell",
                substitui_produto_id=item.produto_id,
            )
    classes_no_pedido = {_classe_produto(item.nome_produto) for item in carrinho.itens}
    if "principal" in classes_no_pedido:
        prioridades = ("bebida", "acompanhamento", "sobremesa")
    elif "acompanhamento" in classes_no_pedido:
        prioridades = ("bebida", "principal", "sobremesa")
    elif "bebida" in classes_no_pedido:
        prioridades = ("principal", "acompanhamento", "sobremesa")
    else:
        return None
    elegiveis = [
        p for p in catalogo
        if p.ativo and p.tenant_id == carrinho.tenant_id
        and p.unidade_id == carrinho.unidade_id
        and p.produto_id not in no_pedido
        and p.preco > 0
        and _classe_produto(p.nome) not in classes_no_pedido
    ]
    for categoria in prioridades:
        candidatos = [p for p in elegiveis if _classe_produto(p.nome) == categoria]
        if candidatos:
            candidato = min(candidatos, key=lambda p: (p.preco, p.produto_id))
            return SugestaoProdutoAtendimento(
                produto_id=candidato.produto_id,
                nome=candidato.nome,
                preco=candidato.preco,
            )
    return None


def _mensagem_oferta(
    oferta: SugestaoProdutoAtendimento,
    carrinho: CarrinhoAtendimento | None = None,
) -> str:
    novo_total = ""
    if carrinho is not None:
        if oferta.tipo == "upsell":
            substituido = next(
                (
                    item
                    for item in carrinho.itens
                    if item.produto_id == oferta.substitui_produto_id
                ),
                None,
            )
            base = carrinho.total - (
                substituido.subtotal if substituido is not None else Decimal(0)
            )
        else:
            base = carrinho.total
        novo_total = f" O pedido fica em R$ {base + oferta.preco:.2f}."
    if oferta.tipo == "upsell":
        return (
            f"Quer trocar seu item pela versão {oferta.nome}, "
            f"por R$ {oferta.preco:.2f}?{novo_total} "
            "Responda sim para trocar ou não para manter."
        )
    return (
        f"Posso sugerir {oferta.nome} por R$ {oferta.preco:.2f} "
        f"para acompanhar seu pedido?{novo_total} "
        "Responda sim para adicionar ou não para seguir."
    )


def _fingerprint(
    *,
    tenant_id: str,
    unidade_id: str,
    conversa_id: str,
    mensagem_id: str,
    itens: tuple[ItemCarrinhoAtendimento, ...],
    modalidade: ModalidadePedidoAtendimento,
    entrega: CotacaoEntregaAtendimento | None = None,
    pagamento: PreferenciaPagamentoAtendimento | None = None,
) -> str:
    entrega_payload = None
    if entrega is not None:
        entrega_payload = (
            entrega.place_id,
            entrega.cep,
            entrega.distancia_metros,
            entrega.eta_rota_minutos,
            entrega.area_id,
            str(entrega.taxa),
            entrega.sla_minutos,
            entrega.sla_maxutos,
            entrega.versao_area,
        )
    pagamento_payload = None
    if pagamento is not None:
        pagamento_payload = (
            pagamento.metodo.value,
            pagamento.momento.value if pagamento.momento is not None else None,
            (
                str(pagamento.valor_para_troco)
                if pagamento.valor_para_troco is not None
                else None
            ),
            # Pagador entra só como hash: fingerprint não carrega CPF/e-mail.
            (
                hashlib.sha256(
                    (
                        f"{pagamento.pagador.nome}\0{pagamento.pagador.email}"
                        f"\0{pagamento.pagador.documento}"
                    ).encode()
                ).hexdigest()
                if pagamento.pagador is not None
                else None
            ),
        )
    payload = [
        tenant_id,
        unidade_id,
        conversa_id,
        mensagem_id,
        modalidade.value,
        [
            (item.produto_id, item.quantidade, str(item.preco_unitario))
            for item in itens
        ],
        entrega_payload,
        pagamento_payload,
    ]
    return hashlib.sha256(
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _estado_operacional(
    carrinho: CarrinhoAtendimento,
    opcoes: OpcoesPagamentoAtendimento | None = None,
) -> EstadoAtendimento:
    if carrinho.modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
        return EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
    if (
        carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
        and carrinho.entrega is None
        and carrinho.endereco_sugerido is not None
        and not carrinho.endereco_confirmado
    ):
        return EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA
    if (
        carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
        and carrinho.entrega is None
    ):
        return EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
    if carrinho.pagamento is None:
        return EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO
    if (
        opcoes is not None
        and carrinho.pagamento.online
        and carrinho.pagamento.pagador is None
        and opcoes.pagador_exigido(carrinho.pagamento.metodo)
    ):
        return EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR
    return EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE


def _mensagem_dados_pagador(carrinho: CarrinhoAtendimento) -> str:
    rotulo = carrinho.pagamento.rotulo if carrinho.pagamento else "pagamento"
    return (
        f"Para gerar a cobrança do {rotulo}, preciso dos dados de quem "
        "vai pagar: nome completo, CPF e e-mail. Pode mandar tudo numa "
        "mensagem só, por exemplo: Maria Silva, CPF 123.456.789-09, "
        "maria@email.com. Se preferir pagar na entrega/retirada, "
        "responda na entrega."
    )


def _mensagem_operacional(
    carrinho: CarrinhoAtendimento,
    opcoes: OpcoesPagamentoAtendimento | None = None,
    etapa_pagamento: str = "inicial",
) -> str:
    opcoes = opcoes or OpcoesPagamentoAtendimento()
    estado = _estado_operacional(carrinho, opcoes)
    if estado is EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA:
        return (
            f"Anotei seu pedido ({_total_rotulo(carrinho)}). "
            "Você prefere:\n1. Retirada\n2. Entrega\n"
            "Responda com o número ou o nome da opção."
        )
    if estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA:
        sugestao = carrinho.endereco_sugerido
        if sugestao is not None:
            return (
                f"Encontrei: {sugestao.rotulo_confirmacao}. "
                "É esse o endereço de entrega?\n"
                "1. Sim, confirmar\n"
                "2. Não, corrigir"
            )
    if estado is EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA:
        if carrinho.endereco_cep_solicitado and not carrinho.endereco_numero_solicitado:
            return (
                f"Anotei o CEP {carrinho.endereco_cep_solicitado}. "
                "Qual é o número do imóvel?"
            )
        if carrinho.endereco_numero_solicitado and not carrinho.endereco_cep_solicitado:
            return f"Anotei o número {carrinho.endereco_numero_solicitado}. Qual é o CEP?"
        if carrinho.endereco_solicitado:
            return (
                f"Anotei o endereço: {carrinho.endereco_solicitado}. "
                "Só falta o CEP para eu confirmar o endereço e "
                "calcular a taxa de entrega. "
                "Qual é o CEP?"
            )
        return (
            "Para entrega, me passa o CEP e o número do imóvel. "
            "Pode mandar os dois juntos ou um de cada vez."
        )
    if estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO:
        if etapa_pagamento == "na_entrega":
            return (
                "Na entrega/retirada, como você prefere?\n"
                f"{_lista_opcoes_pagamento(opcoes_pagamento_na_entrega())}\n"
                "Responda com o número ou o nome. Se for dinheiro, "
                "me diga se precisa de troco e para quanto."
            )
        return (
            f"Resumo do pedido:\n{_resumo_pedido(carrinho)}\n"
            "Como você prefere pagar?\n"
            f"{_lista_opcoes_pagamento(opcoes_pagamento_iniciais(opcoes))}\n"
            "Responda com o número ou o nome."
        )
    if estado is EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR:
        return _mensagem_dados_pagador(carrinho)
    pagamento = carrinho.pagamento
    detalhe_pagamento = ""
    if pagamento is not None:
        detalhe_pagamento = f"Pagamento: {pagamento.rotulo}"
        if pagamento.valor_para_troco is not None:
            detalhe_pagamento += (
                f" (troco para R$ {pagamento.valor_para_troco:.2f})"
            )
        detalhe_pagamento += "\n"
    modalidade = (
        "Entrega" if carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
        else "Retirada"
    )
    aviso_online = ""
    if pagamento is not None and pagamento.online:
        aviso_online = (
            "Ao confirmar, gero a cobrança e te mando para pagar; "
            "o pedido entra na cozinha após a confirmação do pagamento. "
        )
    return (
        f"Resumo do pedido:\n{_resumo_pedido(carrinho)}\n"
        f"{modalidade}. {detalhe_pagamento}"
        f"{aviso_online}"
        "Posso confirmar o pedido? Responda confirmo."
    )


def _proxima_etapa(
    *,
    carrinho: CarrinhoAtendimento,
    sugestao: SugestaoProdutoAtendimento | None,
    auditoria: tuple[tuple[str, str], ...],
    opcoes: OpcoesPagamentoAtendimento | None = None,
    etapa_pagamento: str = "inicial",
) -> tuple[EstadoAtendimento, str, tuple[tuple[str, str], ...]]:
    """Próximo estado sem reperguntar dado já coletado.

    A oferta (no máximo uma) é feita uma única vez, já mostrando o novo
    valor do pedido; aceite mantém modalidade/endereço/pagamento já
    coletados e segue para a próxima pergunta que ainda falta.
    """
    opcoes = opcoes or OpcoesPagamentoAtendimento()
    estado = _estado_operacional(carrinho, opcoes)
    if estado is EstadoAtendimento.AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA:
        # Um "sim" pertence à confirmação do endereço, nunca à oferta.
        return estado, _mensagem_operacional(carrinho, opcoes, etapa_pagamento), auditoria
    if sugestao is not None and ("oferta", "oferecida") not in auditoria:
        return (
            EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA,
            _mensagem_oferta(sugestao, carrinho),
            (*auditoria, ("oferta", "oferecida")),
        )
    auditoria = tuple(
        (k, v) for k, v in auditoria if k != "opcoes_pagamento"
    )
    if estado is EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO:
        chaves = (
            opcoes_pagamento_na_entrega()
            if etapa_pagamento == "na_entrega"
            else opcoes_pagamento_iniciais(opcoes)
        )
        auditoria = (*auditoria, _auditoria_opcoes_pagamento(chaves))
    return (
        estado,
        _mensagem_operacional(carrinho, opcoes, etapa_pagamento),
        auditoria,
    )


def _expiracao_rotulo(expira_em: str | None) -> str:
    if not expira_em:
        return ""
    try:
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        instante = datetime.fromisoformat(expira_em.replace("Z", "+00:00"))
        if instante.tzinfo is None:
            instante = instante.replace(tzinfo=timezone.utc)
        local = instante.astimezone(ZoneInfo("America/Sao_Paulo"))
        return f" Vale até {local.strftime('%H:%M')} de hoje."
    except (ValueError, KeyError):
        return ""


def mensagem_checkout_registrado(
    carrinho: CarrinhoAtendimento,
    checkout,
) -> tuple[EstadoAtendimento, str]:
    """Mensagem verdadeira pós-confirmo conforme quando/como paga (D4).

    Online nunca diz "pagamento confirmado" antes do webhook autoritativo;
    falha de gateway nunca é silêncio e oferece trocar a forma sem perder
    carrinho/endereço.
    """
    pagamento = carrinho.pagamento
    total = f"R$ {carrinho.total:.2f}"
    identificacao = f" Pedido {str(checkout.pedido_id)[:8]}."
    if pagamento is not None and pagamento.online:
        cobranca = getattr(checkout, "cobranca", None)
        if cobranca is not None:
            if pagamento.metodo is MetodoPagamento.PIX and cobranca.pix_copia_cola:
                mensagem = (
                    f"Pedido registrado!{identificacao} Total {total}. "
                    "Para concluir, pague o Pix copia e cola abaixo "
                    f"no seu banco:\n{cobranca.pix_copia_cola}\n"
                    "Assim que o pagamento for confirmado, seu pedido "
                    "entra na cozinha e eu te aviso por aqui."
                    f"{_expiracao_rotulo(cobranca.expira_em)} "
                    "Se preferir outra forma de pagamento, me diga."
                )
                return (
                    EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
                    mensagem,
                )
            if cobranca.pagamento_url:
                rotulo = (
                    "Pix"
                    if pagamento.metodo is MetodoPagamento.PIX
                    else "cartão"
                )
                mensagem = (
                    f"Pedido registrado!{identificacao} Total {total}. "
                    f"Para concluir, pague no link seguro de {rotulo}:\n"
                    f"{cobranca.pagamento_url}\n"
                    "Nunca me passe o número do cartão por aqui. "
                    "Assim que o pagamento for confirmado, seu pedido "
                    "entra na cozinha e eu te aviso por aqui."
                    f"{_expiracao_rotulo(cobranca.expira_em)} "
                    "Se preferir outra forma de pagamento, me diga."
                )
                return (
                    EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
                    mensagem,
                )
        if getattr(checkout, "cobranca_erro", None):
            mensagem = (
                f"Seu pedido ficou registrado (total {total}), mas não "
                "consegui gerar a cobrança online agora. Não se preocupe: "
                "seu pedido e endereço estão guardados. Quer que eu tente "
                "gerar de novo ou prefere pagar na entrega/retirada? "
                "Responda tentar de novo ou na entrega."
            )
            return (
                EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
                mensagem,
            )
        # Compatibilidade: checkout sem cobrança (fakes/legado).
        mensagem = (
            f"Pedido confirmado! Total {total}. "
            "Já enviei para a loja e te aviso por aqui quando "
            "houver novidade do preparo e da entrega."
        )
        return (EstadoAtendimento.CHECKOUT_REGISTRADO, mensagem)
    detalhe = ""
    if pagamento is not None:
        detalhe = f" Pagamento na entrega/retirada: {pagamento.rotulo}"
        if pagamento.valor_para_troco is not None:
            detalhe += f" (troco para R$ {pagamento.valor_para_troco:.2f})"
        detalhe += "."
    mensagem = (
        f"Pedido confirmado! Total {total}.{detalhe} "
        "Já enviei para a loja e te aviso por aqui quando "
        "houver novidade do preparo e da entrega."
    )
    return (EstadoAtendimento.CHECKOUT_REGISTRADO, mensagem)


class ServicoAssistenteAtendimento:
    def __init__(
        self,
        *,
        checkout: PortaCheckoutAssistente,
        handoff: PortaHandoffAssistente,
        opcoes_pagamento: OpcoesPagamentoAtendimento | None = None,
    ) -> None:
        self.checkout = checkout
        self.handoff = handoff
        # Produção sempre injeta as opções reais da unidade (fail-closed:
        # sem gateway homologado, online não aparece). O default só
        # preserva testes unitários do serviço puro.
        self._opcoes = opcoes_pagamento or OpcoesPagamentoAtendimento()

    def _handoff(
        self,
        *,
        contexto: ContextoAtendimento,
        motivo: str,
        snapshot_seguro: dict[str, str | int | bool] | None = None,
    ) -> ResultadoAtendimento:
        metadata: dict[str, str | int | bool] = {
            "cliente_tipo": contexto.cliente.tipo.value,
            "cliente_ref": contexto.cliente.cliente_ref or "novo",
        }
        customer_context = contexto.customer_context
        if customer_context is not None:
            metadata.update(
                {
                    "historico_count": len(customer_context.historico),
                    "possui_endereco_salvo": customer_context.possui_endereco_salvo,
                    "consentimentos_count": len(customer_context.consentimentos),
                }
            )
            if customer_context.historico:
                metadata["ultimo_pedido_id"] = customer_context.historico[0].pedido_id
        if snapshot_seguro:
            metadata.update(snapshot_seguro)
        self.handoff.registrar(
            contexto=contexto.contexto_execucao,
            conversa_id=contexto.conversa_id,
            motivo=motivo,
            metadata_segura=metadata,
        )
        return ResultadoAtendimento(
            estado=EstadoAtendimento.HANDOFF_HUMANO,
            mensagem=(
                "Não consegui concluir esse atendimento com segurança. "
                "Vou encaminhar para atendimento humano."
            ),
            handoff_motivo=motivo,
            auditoria=(("handoff", motivo),),
        )

    def _esclarecer_produto(
        self,
        *,
        intencao: IntencaoAtendimento,
        solicitado: str,
        candidatos: tuple[ProdutoCatalogoAtendimento, ...],
        catalogo_unidade: tuple[ProdutoCatalogoAtendimento, ...],
        itens_resolvidos: tuple[ItemCarrinhoAtendimento, ...],
    ) -> ResultadoAtendimento:
        """Pedido genérico/ambíguo ou fora do cardápio: lista opções reais.

        Nunca fecha pedido com item presumido. O contexto já resolvido
        (itens/modalidade/endereço) vai na auditoria para a próxima
        mensagem ser reinterpretada com ele.
        """
        if candidatos:
            mensagem = (
                f"Temos estas opções de {solicitado.strip()} no cardápio:\n"
                f"{_lista_opcoes(candidatos)}\n"
                "Responda com o número da opção ou o nome."
            )
            tipo = "produto_ambiguo"
        else:
            mensagem = (
                "Não encontrei esse item no nosso cardápio. "
                "Estas são algumas opções disponíveis:\n"
                f"{_lista_opcoes(catalogo_unidade)}\n"
                "Responda com o número da opção ou o nome."
            )
            tipo = "produto_nao_encontrado"
        pendente = "; ".join(
            f"{item.quantidade}x {item.nome_produto}" for item in itens_resolvidos
        )
        if intencao.modalidade is not ModalidadePedidoAtendimento.INDEFINIDA:
            pendente = f"{pendente}; modalidade {intencao.modalidade.value}".strip("; ")
        if intencao.endereco_texto:
            pendente = f"{pendente}; endereço {intencao.endereco_texto}".strip("; ")
        auditoria = (
            ("schema", "valido"),
            ("esclarecimento", tipo),
            ("itens_solicitados", str(len(intencao.itens))),
            ("itens_resolvidos", str(len(itens_resolvidos))),
            _opcoes_auditoria(candidatos or catalogo_unidade),
        )
        if pendente:
            auditoria = (*auditoria, ("pedido_pendente", pendente))
        return ResultadoAtendimento(
            estado=EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
            mensagem=mensagem,
            auditoria=auditoria,
        )

    def interpretar(
        self,
        *,
        contexto: ContextoAtendimento,
        entrada: EntradaAtendimento,
        raw_ia: str,
        catalogo: Iterable[ProdutoCatalogoAtendimento],
    ) -> ResultadoAtendimento:
        if (
            contexto.tenant_id != contexto.contexto_execucao.tenant_id
            or contexto.unidade_id != contexto.contexto_execucao.unidade_id
        ):
            raise ErroAssistenteAtendimento("contexto_atendimento_invalido")

        try:
            intencao: IntencaoAtendimento = parse_intencao_atendimento(raw_ia)
        except ErroAssistenteAtendimento as exc:
            return self._handoff(contexto=contexto, motivo=exc.codigo)

        catalogo = tuple(catalogo)
        catalogo_unidade = tuple(
            produto
            for produto in catalogo
            if produto.ativo
            and produto.tenant_id == contexto.tenant_id
            and produto.unidade_id == contexto.unidade_id
        )
        if not catalogo_unidade:
            # Sem cardápio da unidade não há o que oferecer: fail-closed.
            return self._handoff(
                contexto=contexto,
                motivo="produto_nao_resolvido_exatamente",
                snapshot_seguro={
                    "modalidade": intencao.modalidade.value,
                    "itens_solicitados": len(intencao.itens),
                    "itens_resolvidos": 0,
                },
            )

        if not intencao.itens:
            # Saudação/sem item: acolhe e apresenta o cardápio real.
            return ResultadoAtendimento(
                estado=EstadoAtendimento.AGUARDANDO_ESCLARECIMENTO_PRODUTO,
                mensagem=(
                    "Olá! Que bom falar com você. "
                    "Estas são algumas opções do nosso cardápio:\n"
                    f"{_lista_opcoes(catalogo_unidade)}\n"
                    "Responda com o número da opção ou me diga o que "
                    "você gostaria de pedir."
                ),
                auditoria=(
                    ("schema", "valido"),
                    ("esclarecimento", "sem_item"),
                    _opcoes_auditoria(catalogo_unidade),
                ),
            )

        itens: list[ItemCarrinhoAtendimento] = []
        for solicitado in intencao.itens:
            produto, candidatos = _resolver_produto(
                solicitado.nome_produto, catalogo_unidade
            )
            if produto is None:
                return self._esclarecer_produto(
                    intencao=intencao,
                    solicitado=solicitado.nome_produto,
                    candidatos=candidatos,
                    catalogo_unidade=catalogo_unidade,
                    itens_resolvidos=tuple(itens),
                )
            itens.append(
                ItemCarrinhoAtendimento(
                    produto_id=produto.produto_id,
                    nome_produto=produto.nome,
                    quantidade=solicitado.quantidade,
                    preco_unitario=produto.preco,
                )
            )

        itens_t = tuple(itens)
        pagamento_coletado = (
            _preferencia_coletada(
                metodo=intencao.pagamento,
                troco_para=intencao.troco_para,
                momento=None,
                opcoes=self._opcoes,
            )
            if intencao.pagamento is not None
            else None
        )
        nome_coletado = intencao.cliente_nome.strip()
        carrinho = CarrinhoAtendimento(
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            conversa_id=contexto.conversa_id,
            mensagem_id=entrada.mensagem_id,
            itens=itens_t,
            fingerprint=_fingerprint(
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                conversa_id=contexto.conversa_id,
                mensagem_id=entrada.mensagem_id,
                itens=itens_t,
                modalidade=intencao.modalidade,
                pagamento=pagamento_coletado,
            ),
            modalidade=intencao.modalidade,
            endereco_solicitado=intencao.endereco_texto,
            pagamento=pagamento_coletado,
            cliente_nome=(
                nome_coletado
                if nome_coletado and nome_coletado.casefold() != "cliente"
                else None
            ),
        )

        oferta = _sugerir_complemento(carrinho=carrinho, catalogo=catalogo)

        if contexto.cliente.tipo is TipoClienteAtendimento.NOVO:
            return ResultadoAtendimento(
                estado=EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE,
                mensagem=(
                    f"Entendi o pedido, {_total_rotulo(carrinho)}. "
                    "Para concluir, posso registrar seu contato nesta loja? "
                    "Responda sim para continuar."
                ),
                carrinho=carrinho,
                sugestao=oferta,
                auditoria=(
                    ("schema", "valido"),
                    ("catalogo", "resolucao_exata"),
                    ("cliente", "novo"),
                    ("modalidade", carrinho.modalidade.value),
                ),
            )

        auditoria = (
            ("schema", "valido"),
            ("catalogo", "resolucao_exata"),
            ("cliente", "conhecido"),
            ("modalidade", carrinho.modalidade.value),
        )
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=carrinho, sugestao=oferta, auditoria=auditoria, opcoes=self._opcoes
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=carrinho,
            sugestao=oferta,
            auditoria=auditoria,
        )

    def concluir_cadastro_cliente(
        self,
        *,
        contexto_anterior: ContextoAtendimento,
        resultado: ResultadoAtendimento,
        cliente_ref: str,
    ) -> tuple[ContextoAtendimento, ResultadoAtendimento]:
        """Promove cliente novo já persistido sem repetir a interpretação da IA."""

        if (
            resultado.estado is not EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE
            or resultado.carrinho is None
        ):
            raise ErroAssistenteAtendimento("cadastro_cliente_fora_de_estado")
        if not cliente_ref.strip():
            raise ErroAssistenteAtendimento("cliente_ref_obrigatorio")

        from .contexto import ClienteAtendimento

        novo_contexto = ContextoAtendimento(
            contexto_execucao=contexto_anterior.contexto_execucao,
            conversa_id=contexto_anterior.conversa_id,
            canal=contexto_anterior.canal,
            cliente=ClienteAtendimento(
                tipo=TipoClienteAtendimento.CONHECIDO,
                cliente_ref=cliente_ref.strip(),
            ),
        )
        oferta = resultado.sugestao
        auditoria = (*resultado.auditoria, ("cliente", "registrado"))
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=resultado.carrinho, sugestao=oferta, auditoria=auditoria, opcoes=self._opcoes
        )
        nome = resultado.carrinho.cliente_nome
        saudacao = f"Pronto, {nome}! " if nome else "Pronto! "
        atualizado = ResultadoAtendimento(
            estado=estado,
            mensagem=saudacao + mensagem,
            carrinho=resultado.carrinho,
            sugestao=oferta,
            auditoria=auditoria,
        )
        return novo_contexto, atualizado

    def responder_oferta(
        self,
        *,
        contexto: ContextoAtendimento,
        resultado: ResultadoAtendimento,
        aceitar: bool,
        catalogo: Iterable[ProdutoCatalogoAtendimento],
    ) -> ResultadoAtendimento:
        """Aceite/rejeição explícitos, com recotação canônica antes de adicionar."""
        carrinho = resultado.carrinho
        oferta = resultado.sugestao
        if (
            resultado.estado is not EstadoAtendimento.AGUARDANDO_RESPOSTA_OFERTA
            or carrinho is None or oferta is None
        ):
            raise ErroAssistenteAtendimento("oferta_fora_de_estado")
        if carrinho.tenant_id != contexto.tenant_id or carrinho.unidade_id != contexto.unidade_id:
            raise ErroAssistenteAtendimento("recurso_indisponivel")
        if not aceitar:
            auditoria = (*resultado.auditoria, ("oferta", "recusada"))
            estado, mensagem, auditoria = _proxima_etapa(
                carrinho=carrinho, sugestao=None, auditoria=auditoria, opcoes=self._opcoes
            )
            return ResultadoAtendimento(
                estado=estado,
                mensagem="Tudo bem, seguimos com seu pedido. " + mensagem,
                carrinho=carrinho,
                auditoria=auditoria,
            )
        produto = next(
            (p for p in catalogo if p.produto_id == oferta.produto_id
             and p.ativo and p.tenant_id == contexto.tenant_id
             and p.unidade_id == contexto.unidade_id and p.preco > 0),
            None,
        )
        if produto is None or any(item.produto_id == oferta.produto_id for item in carrinho.itens):
            auditoria = (*resultado.auditoria, ("oferta", "indisponivel"))
            estado, mensagem, auditoria = _proxima_etapa(
                carrinho=carrinho, sugestao=None, auditoria=auditoria, opcoes=self._opcoes
            )
            return ResultadoAtendimento(
                estado=estado,
                mensagem="O complemento não está mais disponível. " + mensagem,
                carrinho=carrinho,
                auditoria=auditoria,
            )
        if produto.preco != oferta.preco:
            auditoria = (*resultado.auditoria, ("oferta", "preco_alterado"))
            estado, mensagem, auditoria = _proxima_etapa(
                carrinho=carrinho, sugestao=None, auditoria=auditoria, opcoes=self._opcoes
            )
            return ResultadoAtendimento(
                estado=estado,
                mensagem="O preço do complemento mudou; não adicionei o item. " + mensagem,
                carrinho=carrinho,
                auditoria=auditoria,
            )
        novo_item = ItemCarrinhoAtendimento(
            produto_id=produto.produto_id,
            nome_produto=produto.nome,
            quantidade=1,
            preco_unitario=produto.preco,
        )
        if oferta.tipo == "upsell":
            substituido = [
                item for item in carrinho.itens
                if item.produto_id == oferta.substitui_produto_id and item.quantidade == 1
            ]
            if len(substituido) != 1:
                raise ErroAssistenteAtendimento("upsell_item_original_indisponivel")
            itens = tuple(
                novo_item if item.produto_id == oferta.substitui_produto_id else item
                for item in carrinho.itens
            )
        else:
            itens = (*carrinho.itens, novo_item)
        pagamento = carrinho.pagamento
        if (
            pagamento is not None
            and pagamento.valor_para_troco is not None
            and pagamento.valor_para_troco
            < sum((i.subtotal for i in itens), start=Decimal(0))
            + carrinho.taxa_entrega
        ):
            # Troco informado não cobre mais o total: reperguntar pagamento.
            pagamento = None
        novo_carrinho = replace(
            carrinho,
            itens=itens,
            pagamento=pagamento,
            fingerprint=_fingerprint(
                tenant_id=carrinho.tenant_id,
                unidade_id=carrinho.unidade_id,
                conversa_id=carrinho.conversa_id,
                mensagem_id=carrinho.mensagem_id,
                itens=itens,
                modalidade=carrinho.modalidade,
                entrega=carrinho.entrega,
                pagamento=pagamento,
            ),
        )
        auditoria = (
            *resultado.auditoria,
            ("oferta", "aceita"),
            ("oferta_produto_id", produto.produto_id),
        )
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=novo_carrinho, sugestao=None, auditoria=auditoria, opcoes=self._opcoes
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem=(
                f"Troquei pelo {produto.nome} por R$ {produto.preco:.2f}. "
                if oferta.tipo == "upsell"
                else f"Adicionei {produto.nome} por R$ {produto.preco:.2f}. "
            )
            + f"Novo {_total_rotulo(novo_carrinho)}. "
            + mensagem,
            carrinho=novo_carrinho,
            auditoria=auditoria,
        )

    def aplicar_dados_coletados(
        self,
        *,
        resultado: ResultadoAtendimento,
        modalidade: ModalidadePedidoAtendimento | None = None,
        endereco_texto: str | None = None,
        pagamento: MetodoPagamento | None = None,
        troco_para: Decimal | None = None,
        cliente_nome: str | None = None,
        momento_pagamento: MomentoPagamentoAtendimento | None = None,
    ) -> ResultadoAtendimento:
        """Aproveita dado útil informado fora do roteiro, sem reperguntar.

        Só preenche o que ainda falta; nunca sobrescreve modalidade já
        definida nem inventa valor. Estado e mensagem atuais são
        preservados — quem conduz a conversa decide a próxima pergunta
        a partir do carrinho atualizado.
        """
        carrinho = resultado.carrinho
        if carrinho is None:
            return resultado
        coletados: list[str] = []
        atualizacoes: dict[str, object] = {}
        if (
            modalidade is not None
            and modalidade is not ModalidadePedidoAtendimento.INDEFINIDA
            and carrinho.modalidade is ModalidadePedidoAtendimento.INDEFINIDA
        ):
            atualizacoes["modalidade"] = modalidade
            coletados.append("modalidade")
        modalidade_final = atualizacoes.get("modalidade", carrinho.modalidade)
        if (
            endereco_texto
            and endereco_texto.strip()
            and modalidade_final is ModalidadePedidoAtendimento.ENTREGA
            and not carrinho.endereco_solicitado
        ):
            atualizacoes["endereco_solicitado"] = " ".join(
                endereco_texto.split()
            )
            coletados.append("endereco")
        if pagamento is not None and carrinho.pagamento is None:
            preferencia = _preferencia_coletada(
                metodo=pagamento,
                troco_para=troco_para,
                momento=momento_pagamento,
                opcoes=self._opcoes,
            )
            if preferencia is not None:
                atualizacoes["pagamento"] = preferencia
                coletados.append("pagamento")
        if cliente_nome and cliente_nome.strip() and not carrinho.cliente_nome:
            atualizacoes["cliente_nome"] = cliente_nome.strip()
            coletados.append("nome")
        if not coletados:
            return resultado
        atualizado = replace(carrinho, **atualizacoes)
        atualizado = replace(
            atualizado,
            fingerprint=_fingerprint(
                tenant_id=atualizado.tenant_id,
                unidade_id=atualizado.unidade_id,
                conversa_id=atualizado.conversa_id,
                mensagem_id=atualizado.mensagem_id,
                itens=atualizado.itens,
                modalidade=atualizado.modalidade,
                entrega=atualizado.entrega,
                pagamento=atualizado.pagamento,
            ),
        )
        return replace(
            resultado,
            carrinho=atualizado,
            auditoria=(
                *resultado.auditoria,
                ("dados_coletados", ",".join(coletados)),
            ),
        )

    def definir_modalidade(
        self,
        *,
        resultado: ResultadoAtendimento,
        modalidade: ModalidadePedidoAtendimento,
    ) -> ResultadoAtendimento:
        carrinho = resultado.carrinho
        if carrinho is None:
            raise ErroAssistenteAtendimento("carrinho_ausente")
        if modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
            raise ErroAssistenteAtendimento("modalidade_atendimento_invalida")
        if carrinho.modalidade is not ModalidadePedidoAtendimento.INDEFINIDA:
            if carrinho.modalidade is not modalidade:
                raise ErroAssistenteAtendimento(
                    "modalidade_alterada_reconfirmacao"
                )
            # Idempotente e avança: modalidade já gravada (ex.: extraída
            # do texto "entrega") não pode prender a conversa repetindo
            # a pergunta — recalcula a próxima etapa (P1, 16/12/2026).
            auditoria = (*resultado.auditoria, ("modalidade", modalidade.value))
            estado, mensagem, auditoria = _proxima_etapa(
                carrinho=carrinho, sugestao=resultado.sugestao, auditoria=auditoria, opcoes=self._opcoes
            )
            return ResultadoAtendimento(
                estado=estado,
                mensagem=mensagem,
                carrinho=carrinho,
                sugestao=resultado.sugestao,
                auditoria=auditoria,
            )

        atualizado = replace(
            carrinho,
            modalidade=modalidade,
            fingerprint=_fingerprint(
                tenant_id=carrinho.tenant_id,
                unidade_id=carrinho.unidade_id,
                conversa_id=carrinho.conversa_id,
                mensagem_id=carrinho.mensagem_id,
                itens=carrinho.itens,
                modalidade=modalidade,
                pagamento=carrinho.pagamento,
            ),
        )
        auditoria = (*resultado.auditoria, ("modalidade", modalidade.value))
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=atualizado, sugestao=resultado.sugestao, auditoria=auditoria, opcoes=self._opcoes
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=atualizado,
            sugestao=resultado.sugestao,
            auditoria=auditoria,
        )

    def aplicar_cotacao_entrega(
        self,
        *,
        contexto: ContextoAtendimento,
        resultado: ResultadoAtendimento,
        cotacao: CotacaoEntregaAtendimento,
    ) -> ResultadoAtendimento:
        carrinho = resultado.carrinho
        if carrinho is None:
            raise ErroAssistenteAtendimento("carrinho_ausente")
        if carrinho.modalidade is not ModalidadePedidoAtendimento.ENTREGA:
            raise ErroAssistenteAtendimento("cotacao_sem_modalidade_entrega")
        if contexto.cliente.tipo is not TipoClienteAtendimento.CONHECIDO:
            raise ErroAssistenteAtendimento("cliente_novo_exige_cadastro_antes_da_cotacao")

        pagamento = carrinho.pagamento
        if (
            pagamento is not None
            and pagamento.valor_para_troco is not None
            and pagamento.valor_para_troco < carrinho.subtotal + cotacao.taxa
        ):
            pagamento = None
        atualizado = replace(
            carrinho,
            entrega=cotacao,
            pagamento=pagamento,
            endereco_cep_solicitado=cotacao.cep,
            endereco_sugerido=None,
            endereco_confirmado=True,
            fingerprint=_fingerprint(
                tenant_id=carrinho.tenant_id,
                unidade_id=carrinho.unidade_id,
                conversa_id=carrinho.conversa_id,
                mensagem_id=carrinho.mensagem_id,
                itens=carrinho.itens,
                modalidade=carrinho.modalidade,
                entrega=cotacao,
                pagamento=pagamento,
            ),
        )
        auditoria = (
            *resultado.auditoria,
            ("endereco", "google_maps_validado"),
            ("area_entrega", cotacao.area_id),
            ("taxa_entrega", str(cotacao.taxa)),
        )
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=atualizado, sugestao=resultado.sugestao, auditoria=auditoria, opcoes=self._opcoes
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem=(
                f"Entrega para {cotacao.nome_area}: taxa R$ {cotacao.taxa:.2f}, "
                f"prazo estimado de {cotacao.sla_minutos} a "
                f"{cotacao.sla_maxutos} min. "
                + mensagem
            ),
            carrinho=atualizado,
            sugestao=resultado.sugestao,
            auditoria=auditoria,
        )

    def escolher_opcao_pagamento(
        self,
        *,
        resultado: ResultadoAtendimento,
        opcao: str,
        valor_para_troco: Decimal | str | float | None = None,
    ) -> ResultadoAtendimento:
        """Escolha numerada da pergunta quando/como paga (D4)."""
        carrinho = resultado.carrinho
        if carrinho is None:
            raise ErroAssistenteAtendimento("carrinho_ausente")
        if opcao == OPCAO_NA_ENTREGA:
            if resultado.estado not in {
                EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
                EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE,
                EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR,
            }:
                raise ErroAssistenteAtendimento("forma_pagamento_fora_de_estado")
            # Segunda pergunta: como paga na entrega/retirada. Limpa a
            # preferência anterior para não fechar com forma presumida.
            atualizado = replace(carrinho, pagamento=None)
            auditoria = (
                *resultado.auditoria,
                ("etapa_pagamento", "na_entrega"),
            )
            estado, mensagem, auditoria = _proxima_etapa(
                carrinho=atualizado,
                sugestao=resultado.sugestao,
                auditoria=auditoria,
                opcoes=self._opcoes,
                etapa_pagamento="na_entrega",
            )
            return ResultadoAtendimento(
                estado=estado,
                mensagem=mensagem,
                carrinho=atualizado,
                sugestao=resultado.sugestao,
                auditoria=auditoria,
            )
        preferencia_opcao = _PREFERENCIA_DA_OPCAO.get(opcao)
        if preferencia_opcao is None:
            raise ErroAssistenteAtendimento("opcao_pagamento_invalida")
        metodo, momento = preferencia_opcao
        return self.definir_pagamento(
            resultado=resultado,
            metodo=metodo,
            momento=momento,
            valor_para_troco=valor_para_troco,
        )

    def definir_pagador(
        self,
        *,
        resultado: ResultadoAtendimento,
        pagador: PagadorAtendimento,
    ) -> ResultadoAtendimento:
        carrinho = resultado.carrinho
        if (
            carrinho is None
            or carrinho.pagamento is None
            or resultado.estado
            is not EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR
        ):
            raise ErroAssistenteAtendimento("dados_pagador_fora_de_estado")
        preferencia = replace(carrinho.pagamento, pagador=pagador)
        atualizado = replace(
            carrinho,
            pagamento=preferencia,
            fingerprint=_fingerprint(
                tenant_id=carrinho.tenant_id,
                unidade_id=carrinho.unidade_id,
                conversa_id=carrinho.conversa_id,
                mensagem_id=carrinho.mensagem_id,
                itens=carrinho.itens,
                modalidade=carrinho.modalidade,
                entrega=carrinho.entrega,
                pagamento=preferencia,
            ),
        )
        auditoria = (*resultado.auditoria, ("pagador", "coletado"))
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=atualizado,
            sugestao=resultado.sugestao,
            auditoria=auditoria,
            opcoes=self._opcoes,
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem="Obrigado! " + mensagem,
            carrinho=atualizado,
            sugestao=resultado.sugestao,
            auditoria=auditoria,
        )

    def definir_pagamento(
        self,
        *,
        resultado: ResultadoAtendimento,
        metodo: MetodoPagamento,
        valor_para_troco: Decimal | str | float | None = None,
        momento: MomentoPagamentoAtendimento | None = None,
        pagador: PagadorAtendimento | None = None,
    ) -> ResultadoAtendimento:
        carrinho = resultado.carrinho
        if carrinho is None:
            raise ErroAssistenteAtendimento("carrinho_ausente")
        if resultado.estado not in {
            EstadoAtendimento.AGUARDANDO_FORMA_PAGAMENTO,
            EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE,
            EstadoAtendimento.AGUARDANDO_DADOS_PAGADOR,
        }:
            raise ErroAssistenteAtendimento("forma_pagamento_fora_de_estado")
        if carrinho.modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
            raise ErroAssistenteAtendimento("modalidade_atendimento_invalida")
        if (
            carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
            and carrinho.entrega is None
        ):
            raise ErroAssistenteAtendimento("entrega_nao_cotada")

        troco = None
        if valor_para_troco is not None:
            try:
                troco = Decimal(str(valor_para_troco)).quantize(Decimal("0.01"))
            except Exception as exc:
                raise ErroAssistenteAtendimento("valor_para_troco_invalido") from exc
            if metodo is not MetodoPagamento.DINHEIRO:
                raise ErroAssistenteAtendimento("troco_somente_para_dinheiro")
            if troco < carrinho.total:
                raise ErroAssistenteAtendimento("valor_para_troco_inferior_total")

        # Nunca prometer o que não cobra: online só com gateway homologado.
        momento_efetivo = momento or (
            MomentoPagamentoAtendimento.AGORA
            if metodo
            in {MetodoPagamento.PIX, MetodoPagamento.CARTAO_CREDITO}
            else MomentoPagamentoAtendimento.NA_ENTREGA
        )
        if momento_efetivo is MomentoPagamentoAtendimento.AGORA:
            if metodo is MetodoPagamento.PIX and not (
                self._opcoes.pix_agora_disponivel
            ):
                raise ErroAssistenteAtendimento("pix_agora_indisponivel")
            if metodo is MetodoPagamento.CARTAO_CREDITO and not (
                self._opcoes.cartao_agora_disponivel
            ):
                raise ErroAssistenteAtendimento("cartao_agora_indisponivel")
        pagador_efetivo = pagador
        if (
            pagador_efetivo is None
            and carrinho.pagamento is not None
            and carrinho.pagamento.online
            and momento_efetivo is MomentoPagamentoAtendimento.AGORA
        ):
            # Troca Pix<->cartão agora reaproveita o pagador já coletado.
            pagador_efetivo = carrinho.pagamento.pagador

        try:
            preferencia = PreferenciaPagamentoAtendimento(
                metodo=metodo,
                valor_para_troco=troco,
                momento=momento_efetivo,
                pagador=(
                    pagador_efetivo
                    if momento_efetivo is MomentoPagamentoAtendimento.AGORA
                    else None
                ),
            )
        except ValueError as exc:
            raise ErroAssistenteAtendimento(str(exc)) from exc

        atualizado = replace(
            carrinho,
            pagamento=preferencia,
            fingerprint=_fingerprint(
                tenant_id=carrinho.tenant_id,
                unidade_id=carrinho.unidade_id,
                conversa_id=carrinho.conversa_id,
                mensagem_id=carrinho.mensagem_id,
                itens=carrinho.itens,
                modalidade=carrinho.modalidade,
                entrega=carrinho.entrega,
                pagamento=preferencia,
            ),
        )

        auditoria = (
            *resultado.auditoria,
            ("metodo_pagamento_solicitado", metodo.value),
            ("momento_pagamento", momento_efetivo.value),
            (
                "troco_para",
                (
                    str(preferencia.valor_para_troco)
                    if preferencia.valor_para_troco is not None
                    else "nao_solicitado"
                ),
            ),
        )
        estado, mensagem, auditoria = _proxima_etapa(
            carrinho=atualizado, sugestao=resultado.sugestao, auditoria=auditoria, opcoes=self._opcoes
        )
        return ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=atualizado,
            sugestao=resultado.sugestao,
            auditoria=auditoria,
        )

    def confirmar(
        self,
        *,
        contexto: ContextoAtendimento,
        resultado: ResultadoAtendimento,
        confirmacao_cliente: bool,
        fingerprint_confirmado: str,
        metodo: MetodoPagamento,
        idempotency_key: str,
    ) -> ResultadoAtendimento:
        carrinho = resultado.carrinho

        if (
            resultado.estado
            is not EstadoAtendimento.AGUARDANDO_CONFIRMACAO_CLIENTE
            or carrinho is None
        ):
            raise ErroAssistenteAtendimento("atendimento_nao_confirmavel")

        if (
            carrinho.tenant_id != contexto.tenant_id
            or carrinho.unidade_id != contexto.unidade_id
        ):
            raise ErroAssistenteAtendimento("recurso_indisponivel")

        if contexto.cliente.tipo is not TipoClienteAtendimento.CONHECIDO:
            raise ErroAssistenteAtendimento(
                "cliente_novo_exige_cadastro_antes_do_checkout"
            )

        if carrinho.modalidade is ModalidadePedidoAtendimento.INDEFINIDA:
            raise ErroAssistenteAtendimento("modalidade_atendimento_invalida")
        if (
            carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA
            and carrinho.entrega is None
        ):
            raise ErroAssistenteAtendimento("entrega_nao_cotada")
        if carrinho.pagamento is None:
            raise ErroAssistenteAtendimento("forma_pagamento_nao_definida")
        if metodo is not carrinho.pagamento.metodo:
            raise ErroAssistenteAtendimento(
                "forma_pagamento_alterada_reconfirmacao_obrigatoria"
            )
        if (
            carrinho.pagamento.online
            and carrinho.pagamento.pagador is None
            and self._opcoes.pagador_exigido(carrinho.pagamento.metodo)
        ):
            raise ErroAssistenteAtendimento("dados_pagador_obrigatorios")

        cliente_ref = contexto.cliente.cliente_ref
        if cliente_ref is None or not cliente_ref.strip():
            raise ErroAssistenteAtendimento("cliente_ref_obrigatorio")

        if not confirmacao_cliente:
            raise ErroAssistenteAtendimento("confirmacao_cliente_obrigatoria")

        if fingerprint_confirmado != carrinho.fingerprint:
            raise ErroAssistenteAtendimento(
                "carrinho_alterado_reconfirmacao_obrigatoria"
            )

        if not idempotency_key.strip():
            raise ErroAssistenteAtendimento("idempotency_key_obrigatoria")

        endereco_ref = None
        if carrinho.modalidade is ModalidadePedidoAtendimento.ENTREGA:
            customer_context = contexto.customer_context
            if (
                customer_context is None
                or customer_context.ultimo_endereco_ref is None
            ):
                raise ErroAssistenteAtendimento(
                    "entrega_sem_referencia_endereco_autorizada"
                )
            endereco_ref = customer_context.ultimo_endereco_ref

        checkout = self.checkout.executar(
            contexto=contexto.contexto_execucao,
            carrinho=carrinho,
            cliente_ref=cliente_ref,
            canal=contexto.canal,
            metodo=carrinho.pagamento.metodo,
            idempotency_key=idempotency_key,
            endereco_ref=endereco_ref,
        )

        estado_final, mensagem_final = mensagem_checkout_registrado(
            carrinho, checkout
        )
        return ResultadoAtendimento(
            estado=estado_final,
            mensagem=mensagem_final,
            carrinho=carrinho,
            checkout=checkout,
            auditoria=(
                ("confirmacao_cliente", "explicita"),
                ("checkout", "autoritativo"),
                ("metodo_pagamento", carrinho.pagamento.metodo.value),
                (
                    "momento_pagamento",
                    carrinho.pagamento.momento.value
                    if carrinho.pagamento.momento is not None
                    else "na_entrega",
                ),
                (
                    "cobranca_online",
                    checkout.cobranca.provedor
                    if checkout.cobranca is not None
                    else (checkout.cobranca_erro or "nao_aplicavel"),
                ),
                ("pedido", checkout.pedido_status),
                (
                    "estoque",
                    "reservado"
                    if checkout.estoque_reservado
                    else "sem_ficha_aplicavel",
                ),
                (
                    "entrega",
                    checkout.entrega_status
                    if checkout.entrega_status is not None
                    else "nao_aplicavel",
                ),
            ),
        )

    # -- D4: pós-checkout online (verdade na conversa) -------------------
    def registrar_pagamento_online_confirmado(
        self, *, resultado: ResultadoAtendimento
    ) -> ResultadoAtendimento:
        """Só chamar após confirmação autoritativa do provedor/webhook."""
        checkout = resultado.checkout
        novo_checkout = (
            replace(checkout, pagamento_status=PagamentoStatus.PAGO)
            if checkout is not None
            else None
        )
        mensagem = (
            "Pagamento confirmado ✅ Seu pedido entrou na cozinha e eu "
            "te aviso por aqui quando houver novidade do preparo e da "
            "entrega."
        )
        return ResultadoAtendimento(
            estado=EstadoAtendimento.CHECKOUT_REGISTRADO,
            mensagem=mensagem,
            carrinho=resultado.carrinho,
            checkout=novo_checkout,
            sugestao=resultado.sugestao,
            auditoria=(
                *resultado.auditoria,
                ("pagamento_online", "confirmado_autoritativo"),
            ),
        )

    def registrar_cobranca_atualizada(
        self,
        *,
        resultado: ResultadoAtendimento,
        checkout: ResultadoCheckoutAssistente,
        preferencia: PreferenciaPagamentoAtendimento | None = None,
    ) -> ResultadoAtendimento:
        """Nova cobrança/troca de forma sem perder carrinho e endereço."""
        carrinho = resultado.carrinho
        if carrinho is not None and preferencia is not None:
            carrinho = replace(carrinho, pagamento=preferencia)
        if carrinho is None:
            raise ErroAssistenteAtendimento("carrinho_ausente")
        estado, mensagem = mensagem_checkout_registrado(carrinho, checkout)
        return ResultadoAtendimento(
            estado=estado,
            mensagem=mensagem,
            carrinho=carrinho,
            checkout=checkout,
            sugestao=resultado.sugestao,
            auditoria=(
                *resultado.auditoria,
                (
                    "cobranca_online",
                    checkout.cobranca.provedor
                    if checkout.cobranca is not None
                    else (checkout.cobranca_erro or "na_entrega"),
                ),
            ),
        )

    def registrar_cobranca_indisponivel(
        self,
        *,
        resultado: ResultadoAtendimento,
        status_cobranca: str,
    ) -> ResultadoAtendimento:
        """Expiração/recusa/divergência: avisa e oferece troca, sem silêncio."""
        textos = {
            "expirado": (
                "A cobrança expirou antes do pagamento. Seu pedido e "
                "endereço continuam guardados. Quer que eu gere uma nova "
                "cobrança ou prefere pagar na entrega/retirada? Responda "
                "tentar de novo ou na entrega."
            ),
            "recusado": (
                "O pagamento não foi aprovado pelo banco/gateway. Seu "
                "pedido e endereço continuam guardados. Quer tentar de "
                "novo ou prefere pagar na entrega/retirada? Responda "
                "tentar de novo ou na entrega."
            ),
            "cancelado": (
                "A cobrança foi cancelada antes do pagamento. Seu pedido "
                "e endereço continuam guardados. Quer que eu gere uma "
                "nova cobrança ou prefere pagar na entrega/retirada? "
                "Responda tentar de novo ou na entrega."
            ),
            "liquidacao_tardia": (
                "Identifiquei um pagamento da cobrança anterior, que já "
                "tinha sido trocada, então não confirmei automaticamente "
                "e avisei a loja para conferir e, se for o caso, "
                "estornar. Não pague de novo por enquanto; seu pedido "
                "está guardado e a equipe te chama por aqui."
            ),
            "divergente": (
                "Recebi um pagamento com valor diferente do pedido, então "
                "não confirmei automaticamente e avisei a loja para "
                "conferir. Seu pedido está guardado; a equipe te chama "
                "por aqui."
            ),
        }
        mensagem = textos.get(
            status_cobranca,
            "Ainda não recebi a confirmação do pagamento. Assim que o "
            "banco confirmar, seu pedido entra na cozinha e eu te aviso. "
            "Se preferir outra forma de pagamento, me diga.",
        )
        return ResultadoAtendimento(
            estado=EstadoAtendimento.AGUARDANDO_PAGAMENTO_ONLINE,
            mensagem=mensagem,
            carrinho=resultado.carrinho,
            checkout=resultado.checkout,
            sugestao=resultado.sugestao,
            auditoria=(
                *resultado.auditoria,
                ("cobranca_online_status", status_cobranca),
            ),
        )
