"""Porta de consulta atendente -> Gerente IA Core (Fase C, etapa C1).

Compoe os dominios existentes atras dos contratos tipados de
``core.assistente_atendimento.contratos_core``. Somente leitura: nenhum
metodo aqui executa acao operacional, confirma pagamento ou altera preco,
estoque, caixa ou KDS. Falha, timeout ou cota estourada degradam com
honestidade (resultado tipado), nunca silencio e nunca dado inventado.

C1 nao liga a porta na conversa: com a flag desligada, toda consulta
retorna ``DESLIGADO`` e o comportamento atual permanece identico.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.assistente_atendimento.contratos_core import (
    CONSULTAS_COM_CONSENTIMENTO,
    AuditoriaConsultaCore,
    ConsentimentoCliente,
    ConsultaCore,
    DisponibilidadeItem,
    RespostaConsultaCore,
    ResultadoConsulta,
    SolicitacaoConsultaCore,
)
from core.assistente_atendimento.flags import fase_c_core_enabled
from infra.gerente_ia.modelos_orm import DisponibilidadeProdutoORM
from infra.legacy_product_scope import listar_produtos_legados

# Leitores deterministicos injetaveis (dominio autoritativo por tras).
LeitorDisponibilidade = Callable[[SolicitacaoConsultaCore], tuple[DisponibilidadeItem, ...]]
VerificadorCota = Callable[[str, str, str], bool]  # tenant, unidade, capability
RegistradorAuditoria = Callable[[AuditoriaConsultaCore], None]


def _valor_linha(row, nome: str):
    if hasattr(row, nome):
        return getattr(row, nome)
    mapping = getattr(row, "_mapping", None)
    if mapping is not None and nome in mapping:
        return mapping[nome]
    raise KeyError(nome)


def leitor_disponibilidade_sqlalchemy(
    session_factory: Callable[[], Session],
    listar_catalogo: Callable[..., object] = listar_produtos_legados,
) -> LeitorDisponibilidade:
    """Disponibilidade real, na mesma ordem da atendente atual.

    Primeiro o catalogo da unidade (tenant/unidade): produto inexistente
    ou de outra unidade nunca volta disponivel. Depois as pausas, que
    sao excecoes sobre o catalogo, nao o catalogo em si.
    """

    def ler(solicitacao: SolicitacaoConsultaCore) -> tuple[DisponibilidadeItem, ...]:
        with session_factory() as session:
            catalogo: set[str] = set()
            for row in listar_catalogo(
                session,
                tenant_id=solicitacao.escopo.tenant_id,
                unidade_id=solicitacao.escopo.unidade_id,
            ):
                nome = str(_valor_linha(row, "nome") or "").strip()
                try:
                    preco = float(_valor_linha(row, "preco_venda") or 0)
                except (TypeError, ValueError):
                    continue
                if not nome or preco < 0:
                    continue
                catalogo.add(str(_valor_linha(row, "id")))
            pausados = {
                str(produto_id)
                for produto_id in session.scalars(
                    select(DisponibilidadeProdutoORM.produto_id).where(
                        DisponibilidadeProdutoORM.tenant_id
                        == solicitacao.escopo.tenant_id,
                        DisponibilidadeProdutoORM.unidade_id
                        == solicitacao.escopo.unidade_id,
                        DisponibilidadeProdutoORM.pausado.is_(True),
                    )
                ).all()
            }
        return tuple(
            DisponibilidadeItem(
                produto_id=produto_id,
                disponivel=produto_id in catalogo and produto_id not in pausados,
            )
            for produto_id in solicitacao.produto_ids
        )

    return ler


class PortaConsultaCore:
    def __init__(
        self,
        *,
        leitor_disponibilidade: LeitorDisponibilidade | None = None,
        verificador_cota: VerificadorCota | None = None,
        registrador_auditoria: RegistradorAuditoria | None = None,
        habilitada: Callable[[], bool] = fase_c_core_enabled,
    ) -> None:
        self._leitor_disponibilidade = leitor_disponibilidade
        self._verificador_cota = verificador_cota
        self._registrador_auditoria = registrador_auditoria
        self._habilitada = habilitada

    def consultar(self, solicitacao: SolicitacaoConsultaCore) -> RespostaConsultaCore:
        inicio = time.monotonic()
        resposta = self._consultar(solicitacao)
        self._auditar(solicitacao, resposta.resultado, inicio)
        return resposta

    def _consultar(self, solicitacao: SolicitacaoConsultaCore) -> RespostaConsultaCore:
        if not self._habilitada():
            return RespostaConsultaCore(
                consulta=solicitacao.consulta,
                resultado=ResultadoConsulta.DESLIGADO,
                motivo_degradacao="fase_c_desligada",
            )
        if (
            solicitacao.consulta in CONSULTAS_COM_CONSENTIMENTO
            and solicitacao.consentimento is not ConsentimentoCliente.VALIDO
        ):
            # Fail-closed: sem consentimento valido, trata como cliente novo.
            return RespostaConsultaCore(
                consulta=solicitacao.consulta,
                resultado=ResultadoConsulta.NEGADO_CONSENTIMENTO,
                motivo_degradacao="consentimento_ausente_ou_revogado",
            )
        if self._verificador_cota is not None:
            try:
                dentro_da_cota = self._verificador_cota(
                    solicitacao.escopo.tenant_id,
                    solicitacao.escopo.unidade_id,
                    solicitacao.capability,
                )
            except Exception:  # noqa: BLE001 - degradacao e regra de contrato
                # Verificador fora do ar nao derruba a conversa nem escapa
                # da auditoria: degrada sem chamar o leitor.
                return self._degradado(solicitacao, "falha_verificacao_cota")
            if not dentro_da_cota:
                return RespostaConsultaCore(
                    consulta=solicitacao.consulta,
                    resultado=ResultadoConsulta.NEGADO_COTA,
                    motivo_degradacao="cota_esgotada",
                )
        try:
            if solicitacao.consulta is ConsultaCore.DISPONIBILIDADE_PRODUTOS:
                if self._leitor_disponibilidade is None:
                    return self._degradado(solicitacao, "leitor_indisponivel")
                return RespostaConsultaCore(
                    consulta=solicitacao.consulta,
                    resultado=ResultadoConsulta.OK,
                    disponibilidade=self._leitor_disponibilidade(solicitacao),
                )
            # Demais consultas nascem na C2/C3; em C1 degradam honestamente.
            return self._degradado(solicitacao, "consulta_ainda_nao_ligada")
        except Exception:  # noqa: BLE001 - degradacao e regra de contrato
            return self._degradado(solicitacao, "falha_consulta")

    @staticmethod
    def _degradado(
        solicitacao: SolicitacaoConsultaCore, motivo: str
    ) -> RespostaConsultaCore:
        return RespostaConsultaCore(
            consulta=solicitacao.consulta,
            resultado=ResultadoConsulta.DEGRADADO,
            motivo_degradacao=motivo,
        )

    def _auditar(
        self,
        solicitacao: SolicitacaoConsultaCore,
        resultado: ResultadoConsulta,
        inicio: float,
    ) -> None:
        if self._registrador_auditoria is None:
            return
        try:
            self._registrador_auditoria(
                AuditoriaConsultaCore(
                    consulta=solicitacao.consulta,
                    tenant_id=solicitacao.escopo.tenant_id,
                    unidade_id=solicitacao.escopo.unidade_id,
                    capability=solicitacao.capability,
                    resultado=resultado,
                    latencia_ms=int((time.monotonic() - inicio) * 1000),
                )
            )
        except Exception:  # noqa: BLE001,S110 - telemetria nao derruba a conversa
            pass
