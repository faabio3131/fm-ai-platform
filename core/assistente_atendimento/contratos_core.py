"""Contratos tipados atendente <-> Gerente IA Core (Fase C, etapa C1).

Consulta somente leitura, em allowlist fechada, sob escopo tenant/unidade e
principal de menor privilegio (papel ATENDIMENTO). A atendente nao ganha
tools operacionais do dono (LEI 6/13): recomendacao e dado tipado, quem
executa e o dominio autoritativo. Nenhum contrato carrega PII: cliente e
referenciado por ``contact://`` opaco e a auditoria registra apenas tipo,
escopo, resultado e latencia.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from .erros import ErroAssistenteAtendimento

_CONTACT_REF = re.compile(r"^contact://[A-Za-z0-9][A-Za-z0-9._\-/]{0,127}$")
_ID_OPACO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")


class ConsultaCore(StrEnum):
    """Allowlist fechada de consultas cognitivas da atendente."""

    DISPONIBILIDADE_PRODUTOS = "disponibilidade_produtos"
    TEMPO_PREPARO_COZINHA = "tempo_preparo_cozinha"
    STATUS_PEDIDO_CLIENTE = "status_pedido_cliente"
    CONTEXTO_CLIENTE_AUTORIZADO = "contexto_cliente_autorizado"
    INFORMACOES_UNIDADE = "informacoes_unidade"


# Capability de orcamento/cota por consulta (FC6: dentro da cota atual,
# medido por capability para precificar depois com dado real).
CAPABILITY_POR_CONSULTA: dict[ConsultaCore, str] = {
    ConsultaCore.DISPONIBILIDADE_PRODUTOS: "core.consulta.disponibilidade",
    ConsultaCore.TEMPO_PREPARO_COZINHA: "core.consulta.preparo",
    ConsultaCore.STATUS_PEDIDO_CLIENTE: "core.consulta.status_pedido",
    ConsultaCore.CONTEXTO_CLIENTE_AUTORIZADO: "core.consulta.contexto_cliente",
    ConsultaCore.INFORMACOES_UNIDADE: "core.consulta.unidade",
}

# Consultas que tratam do cliente exigem consentimento valido (fail-closed).
CONSULTAS_COM_CONSENTIMENTO = frozenset(
    {
        ConsultaCore.STATUS_PEDIDO_CLIENTE,
        ConsultaCore.CONTEXTO_CLIENTE_AUTORIZADO,
    }
)


class ResultadoConsulta(StrEnum):
    OK = "ok"
    DEGRADADO = "degradado"
    NEGADO_ESCOPO = "negado_escopo"
    NEGADO_CONSENTIMENTO = "negado_consentimento"
    NEGADO_COTA = "negado_cota"
    DESLIGADO = "desligado"


class ConsentimentoCliente(StrEnum):
    VALIDO = "valido"
    AUSENTE = "ausente"
    REVOGADO = "revogado"
    AMBIGUO = "ambiguo"


def _validar_id_opaco(valor: str, codigo: str) -> str:
    texto = (valor or "").strip()
    if not _ID_OPACO.match(texto):
        raise ErroAssistenteAtendimento(codigo)
    return texto


@dataclass(frozen=True)
class EscopoConsultaCore:
    """Active Execution Scope da consulta: tenant/unidade provados."""

    tenant_id: str
    unidade_id: str
    papel: str = "atendimento"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "tenant_id", _validar_id_opaco(self.tenant_id, "escopo_invalido")
        )
        object.__setattr__(
            self, "unidade_id", _validar_id_opaco(self.unidade_id, "escopo_invalido")
        )
        if self.papel != "atendimento":
            # Menor privilegio: a porta da atendente nao aceita outro papel.
            raise ErroAssistenteAtendimento("principal_nao_permitido")


@dataclass(frozen=True)
class SolicitacaoConsultaCore:
    consulta: ConsultaCore
    escopo: EscopoConsultaCore
    produto_ids: tuple[str, ...] = field(default_factory=tuple)
    pedido_ref: str | None = None
    contact_ref: str | None = None
    consentimento: ConsentimentoCliente = ConsentimentoCliente.AUSENTE

    def __post_init__(self) -> None:
        if not isinstance(self.consulta, ConsultaCore):
            raise ErroAssistenteAtendimento("consulta_nao_permitida")
        ids = tuple(
            _validar_id_opaco(pid, "produto_id_invalido") for pid in self.produto_ids
        )
        if len(set(ids)) != len(ids):
            raise ErroAssistenteAtendimento("produto_id_duplicado")
        object.__setattr__(self, "produto_ids", ids)
        if self.pedido_ref is not None:
            object.__setattr__(
                self,
                "pedido_ref",
                _validar_id_opaco(self.pedido_ref, "pedido_ref_invalida"),
            )
        if self.contact_ref is not None and not _CONTACT_REF.match(
            self.contact_ref.strip()
        ):
            # Telefone/nome em claro nunca entra no contrato.
            raise ErroAssistenteAtendimento("contact_ref_invalida")
        if self.contact_ref is not None:
            object.__setattr__(self, "contact_ref", self.contact_ref.strip())
        if self.consulta in CONSULTAS_COM_CONSENTIMENTO and not self.contact_ref:
            raise ErroAssistenteAtendimento("contact_ref_obrigatoria")

    @property
    def capability(self) -> str:
        return CAPABILITY_POR_CONSULTA[self.consulta]


@dataclass(frozen=True)
class DisponibilidadeItem:
    produto_id: str
    disponivel: bool
    alternativas_ids: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "produto_id",
            _validar_id_opaco(self.produto_id, "produto_id_invalido"),
        )
        object.__setattr__(
            self,
            "alternativas_ids",
            tuple(
                _validar_id_opaco(pid, "produto_id_invalido")
                for pid in self.alternativas_ids
            ),
        )


@dataclass(frozen=True)
class RespostaConsultaCore:
    consulta: ConsultaCore
    resultado: ResultadoConsulta
    disponibilidade: tuple[DisponibilidadeItem, ...] = field(default_factory=tuple)
    preparo_minutos_min: int | None = None
    preparo_minutos_max: int | None = None
    status_pedido: str | None = None
    # Resumo minimizado e estruturado; nunca historico bruto nem contato.
    resumo_contexto: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    motivo_degradacao: str | None = None

    def __post_init__(self) -> None:
        if (self.preparo_minutos_min is None) != (self.preparo_minutos_max is None):
            raise ErroAssistenteAtendimento("faixa_preparo_invalida")
        if self.preparo_minutos_min is not None and not (
            0 <= self.preparo_minutos_min <= self.preparo_minutos_max  # type: ignore[operator]
        ):
            raise ErroAssistenteAtendimento("faixa_preparo_invalida")
        for chave, _valor in self.resumo_contexto:
            if chave in {"telefone", "nome", "endereco", "prompt", "contato"}:
                raise ErroAssistenteAtendimento("resumo_com_pii")

    @property
    def degradada(self) -> bool:
        return self.resultado is not ResultadoConsulta.OK


@dataclass(frozen=True)
class AuditoriaConsultaCore:
    """Registro auditavel sem PII: tipo, escopo, resultado, latencia."""

    consulta: ConsultaCore
    tenant_id: str
    unidade_id: str
    capability: str
    resultado: ResultadoConsulta
    latencia_ms: int

    def como_dict(self) -> dict[str, object]:
        return {
            "consulta": self.consulta.value,
            "tenant_id": self.tenant_id,
            "unidade_id": self.unidade_id,
            "capability": self.capability,
            "resultado": self.resultado.value,
            "latencia_ms": self.latencia_ms,
        }
