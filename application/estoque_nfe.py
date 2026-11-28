"""Entrada de estoque por XML de NF-e de compra.

Fluxo governado em duas etapas:

1. ``previa``: lê o XML (parser fiscal canônico, sem DOCTYPE/ENTITY), confere que
   a nota foi emitida para o CNPJ da própria unidade e sugere o insumo de cada
   item, sem gravar nada;
2. ``lancar``: relê o XML, aplica somente as linhas confirmadas pelo operador,
   soma a quantidade ao saldo e atualiza o custo unitário pelo valor da nota.

A chave de acesso é registrada por tenant/unidade antes de qualquer alteração;
a mesma nota não entra duas vezes no estoque da mesma unidade.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import Permissao
from infra.estoque_nfe_entradas import ENTRADAS_NFE_ESTOQUE
from infra.fiscal.perfis_sqlalchemy import (
    FiscalIssuerProfileStoreSQLAlchemy,
    FiscalProfileNotFoundError,
)
from infra.legacy_product_scope import (
    atualizar_insumo_legado,
    listar_fichas_por_insumos_legadas,
    listar_insumos_legados,
    obter_insumo_por_id_legado,
)
from infra.transacoes.uow import UnitOfWorkV1
from kordena_fiscal.domain import (
    Cnpj,
    ExecutionScope,
    FiscalDomainError,
    FiscalEnvironment,
)
from kordena_fiscal.inbound.models import FiscalInboundDocument, FiscalInboundSource
from kordena_fiscal.inbound.parser import parse_nfe_xml

QUANTIDADE_MAXIMA = Decimal(1000000)


class ErroEntradaNFe(ValueError):
    """Erro de negócio com código estável para a borda HTTP."""

    def __init__(self, codigo: str, http_status: int = 422) -> None:
        super().__init__(codigo)
        self.codigo = codigo
        self.http_status = http_status


@dataclass(frozen=True)
class LinhaConfirmada:
    linha: int
    insumo_id: int
    quantidade: Decimal


def _normalizar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFD", texto)
    return "".join(c for c in sem_acento if unicodedata.category(c) != "Mn").casefold()


def _dinheiro(valor: Decimal, casas: str = "0.0001") -> Decimal:
    return valor.quantize(Decimal(casas), rounding=ROUND_HALF_UP)


def sugerir_insumo(descricao: str, insumos: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Sugere o insumo cujo nome aparece na descrição do item (maior nome vence).

    É só sugestão: o operador confirma ou troca o insumo antes do lançamento.
    """
    alvo = _normalizar(descricao)
    melhor: dict[str, Any] | None = None
    melhor_tamanho = 0
    for insumo in insumos:
        nome = _normalizar(str(insumo.get("nome") or "")).strip()
        if not nome:
            continue
        candidatos = [nome, nome.split()[0]]
        for candidato in candidatos:
            if len(candidato) >= 3 and candidato in alvo and len(candidato) > melhor_tamanho:
                melhor, melhor_tamanho = insumo, len(candidato)
    return melhor


class AplicacaoEntradaNFeEstoque:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        agora: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._agora = agora or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _autorizar(contexto: ContextoExecucao) -> None:
        if Permissao.ESTOQUE_AJUSTAR not in contexto.permissoes:
            raise PermissionError("seguranca.permissao_insuficiente")

    def _cnpj_unidade(self, contexto: ContextoExecucao) -> Cnpj:
        store = FiscalIssuerProfileStoreSQLAlchemy(self._session_factory)
        for ambiente in (FiscalEnvironment.PRODUCTION, FiscalEnvironment.HOMOLOGATION):
            escopo = ExecutionScope(
                tenant_id=contexto.tenant_id,
                unit_id=contexto.unidade_id,
                environment=ambiente,
                correlation_id=uuid4().hex,
            )
            try:
                return store.resolve(scope=escopo, issued_at=self._agora()).cnpj
            except FiscalProfileNotFoundError:
                continue
        raise ErroEntradaNFe("estoque.nfe_cnpj_unidade_nao_configurado", 409)

    def _ler(self, contexto: ContextoExecucao, xml: bytes) -> FiscalInboundDocument:
        cnpj = self._cnpj_unidade(contexto)
        try:
            return parse_nfe_xml(
                scope=ExecutionScope(
                    tenant_id=contexto.tenant_id,
                    unit_id=contexto.unidade_id,
                    environment=FiscalEnvironment.PRODUCTION,
                    correlation_id=uuid4().hex,
                ),
                recipient_document=cnpj,
                xml_content=xml,
                source=FiscalInboundSource.XML_UPLOAD,
                discovered_at=self._agora(),
            )
        except FiscalDomainError as exc:
            if "recipient" in str(exc):
                raise ErroEntradaNFe("estoque.nfe_de_outro_destinatario") from exc
            raise ErroEntradaNFe("estoque.nfe_invalida") from exc

    @staticmethod
    def _ja_lancada(session: Session, contexto: ContextoExecucao, chave: str) -> bool:
        return (
            session.execute(
                select(ENTRADAS_NFE_ESTOQUE.c.chave_acesso).where(
                    ENTRADAS_NFE_ESTOQUE.c.tenant_id == contexto.tenant_id,
                    ENTRADAS_NFE_ESTOQUE.c.unidade_id == contexto.unidade_id,
                    ENTRADAS_NFE_ESTOQUE.c.chave_acesso == chave,
                )
            ).first()
            is not None
        )

    @staticmethod
    def _impacto_fichas(
        session: Session,
        contexto: ContextoExecucao,
        custos_atuais: dict[int, Decimal],
        custos_novos: dict[int, Decimal],
    ) -> list[dict[str, Any]]:
        """CMV por produto antes e depois da troca de custo dos insumos da nota."""
        if not custos_novos:
            return []
        linhas_afetadas = listar_fichas_por_insumos_legadas(
            session,
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            insumo_ids=tuple(custos_novos),
        )
        produtos = {int(linha["produto_id"]) for linha in linhas_afetadas}
        if not produtos:
            return []
        # Todas as linhas dos produtos afetados, para o CMV completo de cada um.
        todos_insumos = {
            int(row._mapping["id"]): Decimal(str(row._mapping.get("custo_unitario") or 0))
            for row in listar_insumos_legados(
                session,
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
            )
        }
        todos_insumos.update(custos_atuais)
        completas = listar_fichas_por_insumos_legadas(
            session,
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            insumo_ids=tuple(todos_insumos),
        )
        resultado: dict[int, dict[str, Any]] = {}
        for linha in completas:
            produto_id = int(linha["produto_id"])
            if produto_id not in produtos:
                continue
            quantidade = Decimal(str(linha.get("quantidade") or 0))
            insumo_id = int(linha["insumo_id"])
            atual = todos_insumos.get(insumo_id, Decimal(0))
            novo = custos_novos.get(insumo_id, atual)
            item = resultado.setdefault(
                produto_id,
                {
                    "produto_id": str(produto_id),
                    "produto_nome": str(linha.get("produto_nome") or ""),
                    "preco": float(linha.get("preco") or 0),
                    "cmv_atual": Decimal(0),
                    "cmv_novo": Decimal(0),
                },
            )
            item["cmv_atual"] += quantidade * atual
            item["cmv_novo"] += quantidade * novo
        saida = []
        for item in resultado.values():
            item["cmv_atual"] = float(_dinheiro(item["cmv_atual"], "0.01"))
            item["cmv_novo"] = float(_dinheiro(item["cmv_novo"], "0.01"))
            saida.append(item)
        return sorted(saida, key=lambda item: item["produto_nome"])

    def previa(self, contexto: ContextoExecucao, xml: bytes) -> dict[str, Any]:
        self._autorizar(contexto)
        documento = self._ler(contexto, xml)
        with self._session_factory() as session:
            insumos = [
                dict(row._mapping)
                for row in listar_insumos_legados(
                    session,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                )
            ]
            itens = []
            custos_atuais: dict[int, Decimal] = {}
            custos_novos: dict[int, Decimal] = {}
            for item in documento.items:
                sugestao = sugerir_insumo(item.description, insumos)
                custo_nota = (
                    _dinheiro(item.total_value / item.quantity)
                    if item.quantity > 0
                    else Decimal(0)
                )
                if sugestao is not None:
                    insumo_id = int(sugestao["id"])
                    custos_atuais[insumo_id] = Decimal(str(sugestao.get("custo_unitario") or 0))
                    custos_novos[insumo_id] = custo_nota
                itens.append(
                    {
                        "linha": item.line_number,
                        "codigo": item.product_code,
                        "descricao": item.description,
                        "unidade": item.commercial_unit,
                        "quantidade": float(item.quantity),
                        "valor_unitario": float(item.unit_value),
                        "valor_total": float(item.total_value),
                        "insumo_sugerido": (
                            None
                            if sugestao is None
                            else {
                                "id": str(sugestao["id"]),
                                "nome": str(sugestao.get("nome") or ""),
                                "unidade_medida": str(sugestao.get("unidade_medida") or "un"),
                                "custo_unitario": float(sugestao.get("custo_unitario") or 0),
                            }
                        ),
                    }
                )
            return {
                "chave_acesso": documento.access_key.value,
                "fornecedor_cnpj": documento.issuer_document.value,
                "fornecedor_nome": documento.issuer_name,
                "emitida_em": documento.issued_at.isoformat(),
                "ja_lancada": self._ja_lancada(session, contexto, documento.access_key.value),
                "itens": itens,
                "impacto_fichas": self._impacto_fichas(
                    session, contexto, custos_atuais, custos_novos
                ),
            }

    def lancar(
        self,
        contexto: ContextoExecucao,
        xml: bytes,
        linhas: Sequence[LinhaConfirmada],
    ) -> dict[str, Any]:
        self._autorizar(contexto)
        if not linhas:
            raise ErroEntradaNFe("estoque.nfe_sem_itens_confirmados")
        documento = self._ler(contexto, xml)
        por_linha = {item.line_number: item for item in documento.items}
        if len({linha.linha for linha in linhas}) != len(linhas):
            raise ErroEntradaNFe("estoque.nfe_linha_repetida")

        # Soma por insumo: duas linhas do mesmo insumo viram custo médio ponderado.
        agregados: dict[int, dict[str, Decimal]] = {}
        registro: list[dict[str, Any]] = []
        for linha in linhas:
            item = por_linha.get(linha.linha)
            if item is None:
                raise ErroEntradaNFe("estoque.nfe_linha_inexistente")
            if not (Decimal(0) < linha.quantidade <= QUANTIDADE_MAXIMA):
                raise ErroEntradaNFe("estoque.nfe_quantidade_invalida")
            soma = agregados.setdefault(
                linha.insumo_id, {"quantidade": Decimal(0), "valor": Decimal(0)}
            )
            soma["quantidade"] += linha.quantidade
            soma["valor"] += item.total_value
            registro.append(
                {
                    "linha": linha.linha,
                    "descricao": item.description,
                    "insumo_id": str(linha.insumo_id),
                    "quantidade": str(linha.quantidade),
                    "valor_total": str(item.total_value),
                }
            )

        chave = documento.access_key.value
        with UnitOfWorkV1(self._session_factory) as uow:
            session = uow.session
            if session is None:  # pragma: no cover - contrato do UnitOfWorkV1
                raise RuntimeError("uow_sem_sessao")
            custos_atuais: dict[int, Decimal] = {}
            insumos: dict[int, Any] = {}
            for insumo_id in agregados:
                row = obter_insumo_por_id_legado(
                    session,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    insumo_id=insumo_id,
                    for_update=True,
                )
                if row is None:
                    raise ErroEntradaNFe("estoque.nfe_insumo_fora_do_escopo", 404)
                insumos[insumo_id] = row
                custos_atuais[insumo_id] = Decimal(str(row._mapping.get("custo_unitario") or 0))
            try:
                session.execute(
                    insert(ENTRADAS_NFE_ESTOQUE).values(
                        tenant_id=contexto.tenant_id,
                        unidade_id=contexto.unidade_id,
                        chave_acesso=chave,
                        fornecedor_cnpj=documento.issuer_document.value,
                        fornecedor_nome=documento.issuer_name[:256],
                        emitida_em=documento.issued_at,
                        itens_json=json.dumps(registro, ensure_ascii=False),
                        usuario_id=contexto.usuario_id,
                        correlation_id=(contexto.correlation_id or uuid4().hex)[:64],
                        criada_em=self._agora(),
                    )
                )
                session.flush()
            except IntegrityError as exc:
                raise ErroEntradaNFe("estoque.nfe_ja_lancada", 409) from exc

            custos_novos: dict[int, Decimal] = {}
            atualizados = []
            for insumo_id, soma in agregados.items():
                row = insumos[insumo_id]
                saldo = Decimal(str(row._mapping.get("saldo_atual") or 0)) + soma["quantidade"]
                custo = _dinheiro(soma["valor"] / soma["quantidade"])
                custos_novos[insumo_id] = custo
                atualizar_insumo_legado(
                    session,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    insumo_id=insumo_id,
                    valores={"saldo_atual": float(saldo), "custo_unitario": float(custo)},
                )
                atualizados.append(
                    {
                        "insumo_id": str(insumo_id),
                        "nome": str(row._mapping.get("nome") or ""),
                        "quantidade_entrada": float(soma["quantidade"]),
                        "saldo_novo": float(saldo),
                        "custo_anterior": float(custos_atuais[insumo_id]),
                        "custo_novo": float(custo),
                    }
                )
            impacto = self._impacto_fichas(session, contexto, custos_atuais, custos_novos)
            uow.commit()
        return {
            "chave_acesso": chave,
            "fornecedor_nome": documento.issuer_name,
            "insumos": atualizados,
            "impacto_fichas": impacto,
        }
