"""Contratos imutáveis do domínio operacional do Assistente de Atendimento V1."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from core.dominio.enums import PagamentoStatus
from core.pagamentos.modelos import MetodoPagamento


class ModalidadePedidoAtendimento(StrEnum):
    INDEFINIDA = "indefinida"
    RETIRADA = "retirada"
    ENTREGA = "entrega"


class EstadoAtendimento(StrEnum):
    AGUARDANDO_ESCLARECIMENTO_PRODUTO = "aguardando_esclarecimento_produto"
    AGUARDANDO_DADOS_CLIENTE = "aguardando_dados_cliente"
    AGUARDANDO_RESPOSTA_OFERTA = "aguardando_resposta_oferta"
    AGUARDANDO_MODALIDADE_ENTREGA = "aguardando_modalidade_entrega"
    AGUARDANDO_ENDERECO_ENTREGA = "aguardando_endereco_entrega"
    AGUARDANDO_CONFIRMACAO_ENDERECO_ENTREGA = "aguardando_confirmacao_endereco_entrega"
    AGUARDANDO_FORMA_PAGAMENTO = "aguardando_forma_pagamento"
    AGUARDANDO_DADOS_PAGADOR = "aguardando_dados_pagador"
    AGUARDANDO_CONFIRMACAO_CLIENTE = "aguardando_confirmacao_cliente"
    AGUARDANDO_PAGAMENTO_ONLINE = "aguardando_pagamento_online"
    CHECKOUT_REGISTRADO = "checkout_registrado"
    HANDOFF_HUMANO = "handoff_humano"


class MomentoPagamentoAtendimento(StrEnum):
    """Quando o cliente paga, separado de como ele paga (D4)."""

    AGORA = "agora"
    NA_ENTREGA = "na_entrega"


def _documento_valido(digitos: str) -> bool:
    """CPF (11) ou CNPJ (14) com dígitos verificadores; nunca inventa dado."""
    if len(digitos) not in {11, 14} or len(set(digitos)) == 1:
        return False
    numeros = [int(c) for c in digitos]
    if len(digitos) == 11:
        for corte in (9, 10):
            soma = sum(n * (corte + 1 - i) for i, n in enumerate(numeros[:corte]))
            resto = (soma * 10) % 11
            if (0 if resto == 10 else resto) != numeros[corte]:
                return False
        return True
    for corte, pesos in (
        (12, (5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
        (13, (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)),
    ):
        soma = sum(n * p for n, p in zip(numeros[:corte], pesos, strict=True))
        resto = soma % 11
        if (0 if resto < 2 else 11 - resto) != numeros[corte]:
            return False
    return True


@dataclass(frozen=True)
class PagadorAtendimento:
    """Dados do pagador exigidos por alguns gateways (nome/e-mail/CPF).

    Coletados do próprio cliente, usados só para gerar a cobrança e nunca
    ecoados em mensagem, auditoria ou log.
    """

    nome: str
    email: str
    documento: str

    def __post_init__(self) -> None:
        nome = " ".join(self.nome.split())
        email = self.email.strip().casefold()
        documento = "".join(c for c in self.documento if c.isdigit())
        if len(nome) < 2 or len(nome) > 100:
            raise ValueError("pagador_nome_invalido")
        local, _, dominio = email.partition("@")
        if not local or "." not in dominio or " " in email or len(email) > 160:
            raise ValueError("pagador_email_invalido")
        if not _documento_valido(documento):
            raise ValueError("pagador_documento_invalido")
        object.__setattr__(self, "nome", nome)
        object.__setattr__(self, "email", email)
        object.__setattr__(self, "documento", documento)


@dataclass(frozen=True)
class OpcoesPagamentoAtendimento:
    """O que a unidade pode oferecer de verdade (gateway homologado, D4).

    Sem gateway homologado em produção, Pix/cartão "agora" não aparecem:
    nunca prometer o que não cobra. O default permissivo existe só para
    compatibilidade de testes/unitários do serviço puro; o runtime de
    produção sempre resolve as opções reais da unidade (fail-closed).
    """

    pix_agora_disponivel: bool = True
    cartao_agora_disponivel: bool = True
    pagador_exigido_pix: bool = False
    pagador_exigido_cartao: bool = False
    pix_provedor: str | None = None
    cartao_provedor: str | None = None

    @classmethod
    def somente_na_entrega(cls) -> OpcoesPagamentoAtendimento:
        return cls(pix_agora_disponivel=False, cartao_agora_disponivel=False)

    def pagador_exigido(self, metodo: MetodoPagamento) -> bool:
        if metodo is MetodoPagamento.PIX:
            return self.pagador_exigido_pix
        if metodo is MetodoPagamento.CARTAO_CREDITO:
            return self.pagador_exigido_cartao
        return False


@dataclass(frozen=True)
class ProdutoCatalogoAtendimento:
    produto_id: str
    tenant_id: str
    unidade_id: str
    nome: str
    preco: Decimal
    ativo: bool = True

    def __post_init__(self) -> None:
        if (
            not self.produto_id.strip()
            or not self.tenant_id.strip()
            or not self.unidade_id.strip()
            or not self.nome.strip()
            or self.preco < 0
        ):
            raise ValueError("produto_catalogo_atendimento_invalido")


@dataclass(frozen=True)
class ItemIntencaoAtendimento:
    nome_produto: str
    quantidade: int

    def __post_init__(self) -> None:
        if (
            not self.nome_produto.strip()
            or self.quantidade < 1
            or self.quantidade > 100
        ):
            raise ValueError("item_intencao_atendimento_invalido")


@dataclass(frozen=True)
class IntencaoAtendimento:
    cliente_nome: str
    itens: tuple[ItemIntencaoAtendimento, ...]
    resposta_cliente: str
    modalidade: ModalidadePedidoAtendimento = ModalidadePedidoAtendimento.INDEFINIDA
    endereco_texto: str | None = None
    pagamento: MetodoPagamento | None = None
    troco_para: Decimal | None = None

    def __post_init__(self) -> None:
        if not self.cliente_nome.strip() or not self.resposta_cliente.strip():
            raise ValueError("intencao_atendimento_invalida")
        if self.endereco_texto is not None:
            endereco = " ".join(self.endereco_texto.split())
            object.__setattr__(self, "endereco_texto", endereco or None)
        if (
            self.modalidade is not ModalidadePedidoAtendimento.ENTREGA
            and self.endereco_texto is not None
        ):
            raise ValueError("endereco_sem_modalidade_entrega")
        if self.troco_para is not None:
            if self.pagamento is not MetodoPagamento.DINHEIRO:
                raise ValueError("troco_somente_para_dinheiro")
            troco = Decimal(str(self.troco_para)).quantize(Decimal("0.01"))
            if troco <= 0:
                raise ValueError("valor_para_troco_invalido")
            object.__setattr__(self, "troco_para", troco)


@dataclass(frozen=True)
class ItemCarrinhoAtendimento:
    produto_id: str
    nome_produto: str
    quantidade: int
    preco_unitario: Decimal

    @property
    def subtotal(self) -> Decimal:
        return self.preco_unitario * self.quantidade


@dataclass(frozen=True)
class CotacaoEntregaAtendimento:
    endereco_formatado: str
    cep: str
    place_id: str
    latitude: float
    longitude: float
    distancia_metros: int
    eta_rota_minutos: int
    area_id: str
    nome_area: str
    taxa: Decimal
    sla_minutos: int
    sla_maxutos: int
    versao_area: int
    # Número estruturado do imóvel cotado (não relido da string
    # formatada); vazio só em cotação legada desserializada.
    numero: str = ""

    def __post_init__(self) -> None:
        if any(
            not valor.strip()
            for valor in (
                self.endereco_formatado,
                self.cep,
                self.place_id,
                self.area_id,
                self.nome_area,
            )
        ):
            raise ValueError("cotacao_entrega_atendimento_invalida")
        cep = "".join(ch for ch in self.cep if ch.isdigit())
        if len(cep) != 8:
            raise ValueError("cep_entrega_atendimento_invalido")
        if self.distancia_metros < 0 or self.eta_rota_minutos < 1:
            raise ValueError("rota_entrega_atendimento_invalida")
        if self.sla_minutos < 1 or self.sla_maxutos < self.sla_minutos:
            raise ValueError("sla_entrega_atendimento_invalido")
        if self.versao_area < 1 or self.taxa < 0:
            raise ValueError("politica_entrega_atendimento_invalida")
        object.__setattr__(self, "cep", cep)
        object.__setattr__(
            self, "numero", " ".join(str(self.numero).split()).strip()
        )


@dataclass(frozen=True)
class EnderecoSugeridoAtendimento:
    """Sugestão do Maps aguardando aceite explícito do cliente.

    Não é endereço validado, não autoriza cotação e não pode ser salva
    como endereço do cliente. O escopo tenant/unidade faz parte do
    contrato para impedir reaproveitamento entre lojas/unidades.
    """

    tenant_id: str
    unidade_id: str
    cep: str
    numero: str
    logradouro: str
    bairro: str
    cidade: str
    uf: str
    endereco_formatado: str
    place_id: str
    # Vínculo do aceite: conversa + versão do carrinho em que a
    # sugestão foi apresentada. Correção gera nova versão e invalida
    # um "sim" destinado à sugestão anterior.
    conversa_id: str = ""
    carrinho_fingerprint: str = ""
    versao: str = ""
    # Id da mensagem WhatsApp que apresentou esta proposta. Um "sim"
    # citando mensagem anterior não confirma proposta corrigida.
    mensagem_proposta_id: str = ""

    def __post_init__(self) -> None:
        cep = "".join(ch for ch in self.cep if ch.isdigit())
        numero = " ".join(str(self.numero).split()).strip()
        campos = (
            self.tenant_id,
            self.unidade_id,
            numero,
            self.logradouro,
            self.bairro,
            self.cidade,
            self.uf,
            self.endereco_formatado,
            self.place_id,
        )
        if len(cep) != 8 or any(not str(valor).strip() for valor in campos):
            raise ValueError("endereco_sugerido_atendimento_invalido")
        if len(self.uf.strip()) != 2:
            raise ValueError("endereco_sugerido_atendimento_invalido")
        object.__setattr__(self, "cep", cep)
        object.__setattr__(self, "numero", numero)
        object.__setattr__(self, "uf", self.uf.strip().upper())

    @property
    def rotulo_confirmacao(self) -> str:
        return (
            f"{self.logradouro}, {self.numero}, {self.bairro}, {self.cidade}/{self.uf}"
        )


@dataclass(frozen=True)
class PreferenciaPagamentoAtendimento:
    metodo: MetodoPagamento
    valor_para_troco: Decimal | None = None
    momento: MomentoPagamentoAtendimento | None = None
    pagador: PagadorAtendimento | None = None

    def __post_init__(self) -> None:
        momento = self.momento
        if momento is None:
            # Compatibilidade: Pix/crédito sem momento explícito era a
            # preferência "agora"; dinheiro/débito/na-entrega, na entrega.
            momento = (
                MomentoPagamentoAtendimento.AGORA
                if self.metodo in {MetodoPagamento.PIX, MetodoPagamento.CARTAO_CREDITO}
                else MomentoPagamentoAtendimento.NA_ENTREGA
            )
            object.__setattr__(self, "momento", momento)
        if momento is MomentoPagamentoAtendimento.AGORA and self.metodo not in {
            MetodoPagamento.PIX,
            MetodoPagamento.CARTAO_CREDITO,
        }:
            raise ValueError("pagamento_agora_somente_pix_ou_cartao_credito")
        if momento is MomentoPagamentoAtendimento.NA_ENTREGA and self.metodo in {
            MetodoPagamento.PIX,
        }:
            raise ValueError("pix_na_entrega_nao_suportado")
        if self.valor_para_troco is not None:
            valor = Decimal(str(self.valor_para_troco)).quantize(Decimal("0.01"))
            if self.metodo is not MetodoPagamento.DINHEIRO:
                raise ValueError("troco_somente_para_dinheiro")
            if valor <= 0:
                raise ValueError("valor_para_troco_invalido")
            object.__setattr__(self, "valor_para_troco", valor)

    @property
    def online(self) -> bool:
        return self.momento is MomentoPagamentoAtendimento.AGORA

    @property
    def rotulo(self) -> str:
        """Rótulo de cliente, sem prometer liquidação."""
        if self.metodo is MetodoPagamento.PIX:
            return "Pix agora"
        if self.metodo is MetodoPagamento.CARTAO_CREDITO:
            return (
                "cartão agora (link seguro)"
                if self.online
                else "cartão de crédito na maquininha"
            )
        if self.metodo is MetodoPagamento.CARTAO_DEBITO:
            return "cartão de débito na maquininha"
        if self.metodo is MetodoPagamento.DINHEIRO:
            return "dinheiro na entrega/retirada"
        return "pagamento na entrega/retirada"

    def troco_estimado(self, total: Decimal) -> Decimal:
        if self.valor_para_troco is None:
            return Decimal("0.00")
        total_q = Decimal(str(total)).quantize(Decimal("0.01"))
        if self.valor_para_troco < total_q:
            raise ValueError("valor_para_troco_inferior_total")
        return (self.valor_para_troco - total_q).quantize(Decimal("0.01"))


@dataclass(frozen=True)
class CarrinhoAtendimento:
    tenant_id: str
    unidade_id: str
    conversa_id: str
    mensagem_id: str
    itens: tuple[ItemCarrinhoAtendimento, ...]
    fingerprint: str
    modalidade: ModalidadePedidoAtendimento = ModalidadePedidoAtendimento.INDEFINIDA
    endereco_solicitado: str | None = None
    entrega: CotacaoEntregaAtendimento | None = None
    pagamento: PreferenciaPagamentoAtendimento | None = None
    cliente_nome: str | None = None
    endereco_cep_solicitado: str | None = None
    endereco_numero_solicitado: str | None = None
    endereco_sugerido: EnderecoSugeridoAtendimento | None = None
    endereco_confirmado: bool = False

    def __post_init__(self) -> None:
        if self.endereco_cep_solicitado is not None:
            cep = "".join(ch for ch in self.endereco_cep_solicitado if ch.isdigit())
            if len(cep) != 8:
                raise ValueError("cep_solicitado_atendimento_invalido")
            object.__setattr__(self, "endereco_cep_solicitado", cep)
        if self.endereco_numero_solicitado is not None:
            numero = " ".join(str(self.endereco_numero_solicitado).split()).strip()
            if not numero:
                raise ValueError("numero_solicitado_atendimento_invalido")
            object.__setattr__(self, "endereco_numero_solicitado", numero)
        if self.endereco_sugerido is not None and (
            self.endereco_sugerido.tenant_id != self.tenant_id
            or self.endereco_sugerido.unidade_id != self.unidade_id
        ):
            raise ValueError("endereco_sugerido_fora_do_escopo")
        if self.modalidade is ModalidadePedidoAtendimento.ENTREGA:
            return
        if self.entrega is not None:
            raise ValueError("cotacao_sem_modalidade_entrega")
        if self.endereco_sugerido is not None:
            raise ValueError("endereco_sugerido_sem_modalidade_entrega")

    @property
    def subtotal(self) -> Decimal:
        return sum((item.subtotal for item in self.itens), start=Decimal(0))

    @property
    def taxa_entrega(self) -> Decimal:
        return self.entrega.taxa if self.entrega is not None else Decimal(0)

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.taxa_entrega


@dataclass(frozen=True)
class CobrancaOnlineAtendimento:
    """Cobrança gerada no gateway homologado, pronta para o cliente pagar.

    Existir cobrança não é pagamento confirmado: a confirmação só vem do
    webhook/consulta autoritativa do provedor.
    """

    provedor: str
    status_provedor: str
    pix_copia_cola: str | None = None
    qr_code_url: str | None = None
    qr_code_base64: str | None = None
    pagamento_url: str | None = None
    expira_em: str | None = None
    idempotente: bool = False


@dataclass(frozen=True)
class ResultadoCheckoutAssistente:
    pedido_id: str
    pedido_status: str
    pagamento_id: str | None = None
    pagamento_status: PagamentoStatus | None = None
    metodo_pagamento: MetodoPagamento | None = None
    estoque_reservado: bool = False
    estoque_idempotente: bool | None = None
    entrega_id: str | None = None
    entrega_status: str | None = None
    idempotente: bool = False
    cobranca: CobrancaOnlineAtendimento | None = None
    cobranca_erro: str | None = None


@dataclass(frozen=True)
class SugestaoProdutoAtendimento:
    """Oferta informativa, sem autoridade para modificar o carrinho."""

    produto_id: str
    nome: str
    preco: Decimal
    tipo: str = "cross_sell"
    substitui_produto_id: str | None = None


@dataclass(frozen=True)
class ResultadoAtendimento:
    estado: EstadoAtendimento
    mensagem: str
    carrinho: CarrinhoAtendimento | None = None
    checkout: ResultadoCheckoutAssistente | None = None
    handoff_motivo: str | None = None
    sugestao: SugestaoProdutoAtendimento | None = None
    auditoria: tuple[tuple[str, str], ...] = field(default_factory=tuple)
