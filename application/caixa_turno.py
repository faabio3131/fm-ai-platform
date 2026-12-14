"""Caixa do turno: fundo de troco, sangria/suprimento e fechamento conferido.

O dinheiro esperado na gaveta é calculado a partir do ledger canônico de
pagamentos (``transacoes_pagamento_v1``): confirmações em dinheiro menos
estornos em dinheiro ocorridos dentro da janela do turno, na mesma
tenant/unidade. O troco não entra no ledger (o pagamento registra o valor da
conta), então o valor já é líquido do troco devolvido.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.pagamentos.modelos_orm import TransacaoPagamentoORM
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.caixa_turno_tabelas import CAIXA_MOVIMENTOS, CAIXA_TURNOS
from infra.transacoes.uow import UnitOfWorkV1

VALOR_MAXIMO = Decimal("1000000.00")
_CENTAVO = Decimal("0.01")


class ErroCaixaTurno(ValueError):
    """Erro de negócio com código estável para a borda HTTP."""

    def __init__(self, codigo: str, http_status: int = 409) -> None:
        super().__init__(codigo)
        self.codigo = codigo
        self.http_status = http_status


def _valor(valor: Decimal | str | float, *, campo: str, zero: bool = False) -> Decimal:
    try:
        convertido = Decimal(str(valor)).quantize(_CENTAVO, rounding=ROUND_HALF_UP)
    except Exception as exc:
        raise ErroCaixaTurno(f"caixa.{campo}_invalido", 422) from exc
    minimo_ok = convertido >= 0 if zero else convertido > 0
    if not minimo_ok or convertido > VALOR_MAXIMO:
        raise ErroCaixaTurno(f"caixa.{campo}_invalido", 422)
    return convertido


def _utc(valor: Any) -> datetime:
    if isinstance(valor, datetime):
        return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)
    raise ErroCaixaTurno("caixa.data_invalida", 500)


@dataclass(frozen=True)
class _Escopo:
    tenant_id: str
    unidade_id: str


class AplicacaoCaixaTurno:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        agora: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._agora = agora or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _exigir(contexto: ContextoExecucao, *permissoes: Permissao) -> None:
        if not any(permissao in contexto.permissoes for permissao in permissoes):
            raise PermissionError("seguranca.permissao_insuficiente")

    @staticmethod
    def _turno_aberto(
        session: Session, contexto: ContextoExecucao, *, para_atualizar: bool = False
    ) -> Row[Any] | None:
        stmt = select(CAIXA_TURNOS).where(
            CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
            CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
            CAIXA_TURNOS.c.status == "aberto",
        )
        if para_atualizar:
            stmt = stmt.with_for_update()
        return session.execute(stmt).first()

    @staticmethod
    def _ultimo_fechado(session: Session, contexto: ContextoExecucao) -> Row[Any] | None:
        return session.execute(
            select(CAIXA_TURNOS)
            .where(
                CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
                CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
                CAIXA_TURNOS.c.status == "fechado",
            )
            .order_by(CAIXA_TURNOS.c.fechado_em.desc())
            .limit(1)
        ).first()

    @staticmethod
    def _dinheiro_vendas(
        session: Session, contexto: ContextoExecucao, inicio: datetime, fim: datetime
    ) -> Decimal:
        def soma(*tipos: str) -> Decimal:
            valor = session.scalar(
                select(func.coalesce(func.sum(TransacaoPagamentoORM.valor), 0)).where(
                    TransacaoPagamentoORM.tenant_id == contexto.tenant_id,
                    TransacaoPagamentoORM.unidade_id == contexto.unidade_id,
                    TransacaoPagamentoORM.metodo == "dinheiro",
                    TransacaoPagamentoORM.status == "confirmada",
                    TransacaoPagamentoORM.tipo.in_(tipos),
                    TransacaoPagamentoORM.occurred_at >= inicio,
                    TransacaoPagamentoORM.occurred_at <= fim,
                )
            )
            return Decimal(str(valor or 0))

        return (soma("confirmacao", "reversao_estorno") - soma("estorno")).quantize(_CENTAVO)

    @staticmethod
    def _movimentos(session: Session, escopo: _Escopo, turno_id: str) -> list[Row[Any]]:
        return list(
            session.execute(
                select(CAIXA_MOVIMENTOS)
                .where(
                    CAIXA_MOVIMENTOS.c.tenant_id == escopo.tenant_id,
                    CAIXA_MOVIMENTOS.c.unidade_id == escopo.unidade_id,
                    CAIXA_MOVIMENTOS.c.turno_id == turno_id,
                )
                .order_by(CAIXA_MOVIMENTOS.c.criado_em, CAIXA_MOVIMENTOS.c.id)
            ).all()
        )

    def _resumo(self, session: Session, contexto: ContextoExecucao, turno: Row[Any]) -> dict[str, Any]:
        dados = turno._mapping
        escopo = _Escopo(contexto.tenant_id, contexto.unidade_id)
        fim = _utc(dados["fechado_em"]) if dados["fechado_em"] is not None else self._agora()
        vendas = (
            Decimal(str(dados["dinheiro_vendas_fechamento"]))
            if dados["dinheiro_vendas_fechamento"] is not None
            else self._dinheiro_vendas(session, contexto, _utc(dados["aberto_em"]), fim)
        )
        movimentos = self._movimentos(session, escopo, str(dados["id"]))
        sangrias = sum(
            (Decimal(str(m._mapping["valor"])) for m in movimentos if m._mapping["tipo"] == "sangria"),
            Decimal(0),
        )
        suprimentos = sum(
            (Decimal(str(m._mapping["valor"])) for m in movimentos if m._mapping["tipo"] == "suprimento"),
            Decimal(0),
        )
        fundo = Decimal(str(dados["fundo_troco"]))
        esperado = (fundo + vendas + suprimentos - sangrias).quantize(_CENTAVO)

        def texto(valor: Any) -> str | None:
            return None if valor is None else str(Decimal(str(valor)).quantize(_CENTAVO))

        return {
            "turno_id": str(dados["id"]),
            "status": str(dados["status"]),
            "versao": int(dados["versao"]),
            "aberto_em": _utc(dados["aberto_em"]).isoformat(),
            "aberto_por": str(dados["aberto_por"]),
            "fechado_em": None if dados["fechado_em"] is None else _utc(dados["fechado_em"]).isoformat(),
            "fechado_por": dados["fechado_por"],
            "fundo_troco": texto(fundo),
            "dinheiro_vendas": texto(vendas),
            "suprimentos": texto(suprimentos),
            "sangrias": texto(sangrias),
            "esperado": texto(esperado),
            "contado": texto(dados["contado_fechamento"]),
            "diferenca": texto(dados["diferenca_fechamento"]),
            "observacao": dados["observacao_fechamento"],
            "movimentos": [
                {
                    "movimento_id": str(m._mapping["id"]),
                    "tipo": str(m._mapping["tipo"]),
                    "valor": texto(m._mapping["valor"]),
                    "motivo": str(m._mapping["motivo"]),
                    "usuario_id": str(m._mapping["usuario_id"]),
                    "criado_em": _utc(m._mapping["criado_em"]).isoformat(),
                }
                for m in movimentos
            ],
        }

    # ------------------------------------------------------------------ casos de uso
    def situacao(self, contexto: ContextoExecucao) -> dict[str, Any]:
        self._exigir(
            contexto, Permissao.CAIXA_ABRIR, Permissao.CAIXA_FECHAR, Permissao.FINANCEIRO_VISUALIZAR
        )
        with self._session_factory() as session:
            aberto = self._turno_aberto(session, contexto)
            fechado = self._ultimo_fechado(session, contexto)
            return {
                "turno_aberto": None if aberto is None else self._resumo(session, contexto, aberto),
                "ultimo_fechado": None if fechado is None else self._resumo(session, contexto, fechado),
            }

    def abrir(
        self, contexto: ContextoExecucao, *, fundo_troco: Decimal | str, idempotency_key: str
    ) -> dict[str, Any]:
        self._exigir(contexto, Permissao.CAIXA_ABRIR)
        fundo = _valor(fundo_troco, campo="fundo_troco", zero=True)
        with UnitOfWorkV1(self._session_factory) as uow:
            session = self._sessao(uow)
            repetido = session.execute(
                select(CAIXA_TURNOS).where(
                    CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
                    CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
                    CAIXA_TURNOS.c.idempotency_key_abertura == idempotency_key,
                )
            ).first()
            if repetido is not None:
                if Decimal(str(repetido._mapping["fundo_troco"])) != fundo:
                    raise ErroCaixaTurno("caixa.idempotencia_divergente")
                return self._resumo(session, contexto, repetido)
            if self._turno_aberto(session, contexto) is not None:
                raise ErroCaixaTurno("caixa.turno_ja_aberto")
            turno_id = uuid4().hex
            try:
                session.execute(
                    insert(CAIXA_TURNOS).values(
                        id=turno_id,
                        tenant_id=contexto.tenant_id,
                        unidade_id=contexto.unidade_id,
                        status="aberto",
                        chave_aberto="aberto",
                        fundo_troco=fundo,
                        aberto_em=self._agora(),
                        aberto_por=contexto.usuario_id,
                        idempotency_key_abertura=idempotency_key,
                        versao=1,
                    )
                )
                session.flush()
            except IntegrityError as exc:
                raise ErroCaixaTurno("caixa.turno_ja_aberto") from exc
            turno = self._turno_aberto(session, contexto)
            assert turno is not None
            resultado = self._resumo(session, contexto, turno)
            uow.commit()
            return resultado

    def registrar_movimento(
        self,
        contexto: ContextoExecucao,
        *,
        tipo: str,
        valor: Decimal | str,
        motivo: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if tipo == "sangria":
            self._exigir(contexto, Permissao.CAIXA_FECHAR)
        elif tipo == "suprimento":
            self._exigir(contexto, Permissao.CAIXA_ABRIR)
        else:
            raise ErroCaixaTurno("caixa.tipo_movimento_invalido", 422)
        quantia = _valor(valor, campo="valor")
        texto_motivo = motivo.strip()[:240] or (
            "Sangria para o cofre" if tipo == "sangria" else "Reforço de troco"
        )
        with UnitOfWorkV1(self._session_factory) as uow:
            session = self._sessao(uow)
            turno = self._turno_aberto(session, contexto, para_atualizar=True)
            if turno is None:
                raise ErroCaixaTurno("caixa.turno_nao_aberto")
            repetido = session.execute(
                select(CAIXA_MOVIMENTOS).where(
                    CAIXA_MOVIMENTOS.c.tenant_id == contexto.tenant_id,
                    CAIXA_MOVIMENTOS.c.unidade_id == contexto.unidade_id,
                    CAIXA_MOVIMENTOS.c.idempotency_key == idempotency_key,
                )
            ).first()
            if repetido is not None:
                igual = (
                    repetido._mapping["tipo"] == tipo
                    and Decimal(str(repetido._mapping["valor"])) == quantia
                )
                if not igual:
                    raise ErroCaixaTurno("caixa.idempotencia_divergente")
                return self._resumo(session, contexto, turno)
            if tipo == "sangria":
                disponivel = Decimal(self._resumo(session, contexto, turno)["esperado"])
                if quantia > disponivel:
                    raise ErroCaixaTurno("caixa.sangria_maior_que_saldo", 422)
            session.execute(
                insert(CAIXA_MOVIMENTOS).values(
                    id=uuid4().hex,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    turno_id=turno._mapping["id"],
                    tipo=tipo,
                    valor=quantia,
                    motivo=texto_motivo,
                    usuario_id=contexto.usuario_id,
                    correlation_id=(contexto.correlation_id or uuid4().hex)[:64],
                    idempotency_key=idempotency_key,
                    criado_em=self._agora(),
                )
            )
            # A conferência fica obsoleta quando um movimento novo muda o saldo.
            # Replays retornam antes daqui e não avançam a versão.
            atualizado = session.execute(
                update(CAIXA_TURNOS)
                .where(
                    CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
                    CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
                    CAIXA_TURNOS.c.id == turno._mapping["id"],
                    CAIXA_TURNOS.c.status == "aberto",
                    CAIXA_TURNOS.c.versao == turno._mapping["versao"],
                )
                .values(versao=CAIXA_TURNOS.c.versao + 1)
                .returning(CAIXA_TURNOS)
            ).first()
            if atualizado is None:
                raise ErroCaixaTurno("caixa.versao_divergente")
            resultado = self._resumo(session, contexto, atualizado)
            uow.commit()
            return resultado

    def fechar(
        self,
        contexto: ContextoExecucao,
        *,
        valor_contado: Decimal | str,
        versao_esperada: int,
        observacao: str = "",
    ) -> dict[str, Any]:
        self._exigir(contexto, Permissao.CAIXA_FECHAR)
        contado = _valor(valor_contado, campo="valor_contado", zero=True)
        with UnitOfWorkV1(self._session_factory) as uow:
            session = self._sessao(uow)
            turno = self._turno_aberto(session, contexto, para_atualizar=True)
            if turno is None:
                raise ErroCaixaTurno("caixa.turno_nao_aberto")
            if int(turno._mapping["versao"]) != versao_esperada:
                raise ErroCaixaTurno("caixa.versao_divergente")
            fechamento = self._agora()
            vendas = self._dinheiro_vendas(
                session, contexto, _utc(turno._mapping["aberto_em"]), fechamento
            )
            resumo = self._resumo(session, contexto, turno)
            esperado = (
                Decimal(resumo["fundo_troco"])
                + vendas
                + Decimal(resumo["suprimentos"])
                - Decimal(resumo["sangrias"])
            ).quantize(_CENTAVO)
            resultado_update = session.execute(
                update(CAIXA_TURNOS)
                .where(
                    CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
                    CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
                    CAIXA_TURNOS.c.id == turno._mapping["id"],
                    CAIXA_TURNOS.c.versao == versao_esperada,
                )
                .values(
                    status="fechado",
                    chave_aberto=None,
                    fechado_em=fechamento,
                    fechado_por=contexto.usuario_id,
                    dinheiro_vendas_fechamento=vendas,
                    esperado_fechamento=esperado,
                    contado_fechamento=contado,
                    diferenca_fechamento=(contado - esperado).quantize(_CENTAVO),
                    observacao_fechamento=observacao.strip()[:500] or None,
                    versao=versao_esperada + 1,
                )
            )
            if getattr(resultado_update, "rowcount", 1) != 1:
                raise ErroCaixaTurno("caixa.versao_divergente")
            fechado = session.execute(
                select(CAIXA_TURNOS).where(
                    CAIXA_TURNOS.c.tenant_id == contexto.tenant_id,
                    CAIXA_TURNOS.c.unidade_id == contexto.unidade_id,
                    CAIXA_TURNOS.c.id == turno._mapping["id"],
                )
            ).one()
            resultado = self._resumo(session, contexto, fechado)
            uow.commit()
            return resultado

    @staticmethod
    def _sessao(uow: UnitOfWorkV1) -> Session:
        if uow.session is None:  # pragma: no cover - contrato do UnitOfWorkV1
            raise RuntimeError("uow_sem_sessao")
        return uow.session
