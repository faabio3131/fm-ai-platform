"""Compatibilidade segura entre escopo canônico V1 e ``loja_id`` legado.

Código novo nunca infere a loja legada pela quantidade de lojas existentes.
O vínculo deve existir explicitamente em ``fm_unidade_loja_legacy_v1``.

Isso mantém a camada legada atrás de uma fronteira fail-closed e evita vazamento
entre tenants/unidades quando a base crescer.
"""

from __future__ import annotations

from collections.abc import Sequence
from threading import RLock
from typing import Any, cast
from weakref import WeakKeyDictionary

from sqlalchemy import Integer, MetaData, String, Table, insert, inspect, select
from sqlalchemy.engine import CursorResult, Engine
from sqlalchemy.exc import IntegrityError, NoSuchTableError
from sqlalchemy.orm import Session


class ErroEscopoLojaLegada(RuntimeError):
    """Não foi possível determinar com segurança a loja legada."""


_MAPPING_TABLE = "fm_unidade_loja_legacy_v1"

# A estrutura das tabelas muda com migrations, não com requisições de venda.
# Guardar somente metadata estrutural por Engine: NUNCA valores de produto,
# tenant, unidade, loja, preço ou decisões de autorização.
_REFLECTION_CACHE_LOCK = RLock()
_REFLECTION_CACHE: WeakKeyDictionary[Engine, dict[str, Table]] = WeakKeyDictionary()


def invalidar_cache_reflexao_legada(engine: Engine) -> None:
    """Invalida metadata após migrations ou alteração governada de schema."""
    with _REFLECTION_CACHE_LOCK:
        _REFLECTION_CACHE.pop(engine, None)


def _tabela_refletida(session: Session, nome_tabela: str) -> Table:
    """Reflete uma vez por Engine, isolando conexões e mantendo SQL scoped.

    Sessões ligadas diretamente a Connection não compartilham metadata.
    Erros de rede/pool/DB propagam intactos: jamais virarão erro 403 de escopo.
    """
    bind = session.get_bind()
    if not isinstance(bind, Engine):
        return Table(nome_tabela, MetaData(), autoload_with=session.connection())

    with _REFLECTION_CACHE_LOCK:
        tabelas = _REFLECTION_CACHE.get(bind)
        if tabelas is not None and nome_tabela in tabelas:
            return tabelas[nome_tabela]
        # Não cachear tentativas falhas: schema pode estar ausente/indisponível.
        tabela = Table(nome_tabela, MetaData(), autoload_with=session.connection())
        if tabelas is None:
            tabelas = {}
            _REFLECTION_CACHE[bind] = tabelas
        tabelas[nome_tabela] = tabela
        return tabela



def _valor_loja_para_coluna(coluna, loja_id: int) -> int | str:
    """Preserva compatibilidade com ``produtos.loja_id`` textual legado."""

    if isinstance(coluna.type, Integer):
        return int(loja_id)
    if isinstance(coluna.type, String):
        return str(int(loja_id))
    raise ErroEscopoLojaLegada(
        f"tipo de loja_id não suportado em {coluna.table.name}"
    )


def resolver_loja_id_legada(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
) -> int:
    tenant = str(tenant_id).strip()
    unidade = str(unidade_id).strip()

    if not tenant:
        raise ErroEscopoLojaLegada("tenant_id vazio")
    if not unidade:
        raise ErroEscopoLojaLegada("unidade_id vazio")

    try:
        mapping = _tabela_refletida(session, _MAPPING_TABLE)
    except NoSuchTableError as exc:
        raise ErroEscopoLojaLegada(
            "mapeamento canônico unidade/loja ausente; "
            "execute a migration comercial correspondente"
        ) from exc

    stmt = (
        select(mapping.c.loja_id)
        .where(mapping.c.tenant_id == tenant)
        .where(mapping.c.unidade_id == unidade)
        .where(mapping.c.ativo.is_(True))
    )

    resultados: tuple[Any, ...] = tuple(session.execute(stmt).scalars())

    if not resultados:
        tabelas = set(inspect(session.connection()).get_table_names())
        if "fm_unidades_admin_v1" in tabelas:
            unidades_admin = _tabela_refletida(session, "fm_unidades_admin_v1")
            unidade_row = session.execute(
                select(
                    unidades_admin.c.nome_fantasia,
                    unidades_admin.c.ativa,
                )
                .where(unidades_admin.c.tenant_id == tenant)
                .where(unidades_admin.c.unidade_id == unidade_id)
            ).first()
            if unidade_row is not None and bool(unidade_row.ativa):
                nome_fantasia = str(
                    unidade_row.nome_fantasia or unidade_id
                ).strip()
                loja_id = garantir_loja_legada_para_escopo(
                    session,
                    tenant_id=tenant,
                    unidade_id=unidade_id,
                    nome_fantasia=nome_fantasia or unidade_id,
                )
                return int(loja_id)

        raise ErroEscopoLojaLegada(
            "nenhuma loja legada mapeada para tenant/unidade autenticados"
        )

    if len(resultados) != 1:
        raise ErroEscopoLojaLegada(
            "mapeamento de loja legada ambíguo para tenant/unidade autenticados"
        )

    return int(resultados[0])


def garantir_loja_legada_para_escopo(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    nome_fantasia: str,
) -> int:
    """Cria idempotentemente a ponte explícita para uma unidade nova.

    Não infere nem reaproveita lojas existentes. Cada novo escopo recebe uma
    loja legada própria e a constraint UNIQUE(loja_id) preserva isolamento.
    Em corrida concorrente, o savepoint é descartado e o vínculo vencedor é
    relido; nenhum registro de loja órfão é mantido.
    """

    tenant = str(tenant_id).strip()
    unidade = str(unidade_id).strip()
    nome = " ".join(str(nome_fantasia).split())
    if not tenant:
        raise ErroEscopoLojaLegada("tenant_id vazio")
    if not unidade:
        raise ErroEscopoLojaLegada("unidade_id vazio")
    if not nome or len(nome) > 255:
        raise ErroEscopoLojaLegada("nome_fantasia invalido")

    try:
        mapping = _tabela_refletida(session, _MAPPING_TABLE)
        lojas = _tabela_refletida(session, "lojas")
    except NoSuchTableError as exc:
        raise ErroEscopoLojaLegada(
            "estrutura legada de unidade/loja ausente"
        ) from exc

    def existente() -> int | None:
        row = session.execute(
            select(mapping.c.loja_id, mapping.c.ativo)
            .where(mapping.c.tenant_id == tenant)
            .where(mapping.c.unidade_id == unidade)
        ).first()
        if row is None:
            return None
        if not bool(row.ativo):
            raise ErroEscopoLojaLegada(
                "mapeamento unidade/loja existente esta inativo"
            )
        loja_id = int(row.loja_id)
        loja_existe = session.execute(
            select(lojas.c.id).where(lojas.c.id == loja_id)
        ).scalar_one_or_none()
        if loja_existe is None:
            raise ErroEscopoLojaLegada(
                "mapeamento unidade/loja referencia loja inexistente"
            )
        return loja_id

    current = existente()
    if current is not None:
        return current

    try:
        with session.begin_nested():
            loja_id = int(
                session.execute(
                    insert(lojas)
                    .values(nome_fantasia=nome)
                    .returning(lojas.c.id)
                ).scalar_one()
            )
            session.execute(
                insert(mapping).values(
                    tenant_id=tenant,
                    unidade_id=unidade,
                    loja_id=loja_id,
                    ativo=True,
                )
            )
    except IntegrityError as exc:
        current = existente()
        if current is None:
            raise ErroEscopoLojaLegada(
                "conflito ao provisionar mapeamento unidade/loja"
            ) from exc
        return current

    return loja_id


def reconciliar_lojas_legadas_unidades_admin(session: Session) -> int:
    """Provisiona mappings ausentes para unidades administrativas canônicas ativas.

    Não reutiliza nem infere lojas históricas. Cada unidade sem mapping recebe uma
    loja legada nova e exclusiva, preservando o isolamento tenant/unidade.
    Retorna a quantidade de mappings criados.
    """

    bind = session.connection()
    tabelas = set(inspect(bind).get_table_names())
    obrigatorias = {
        "fm_unidades_admin_v1",
        "fm_unidade_loja_legacy_v1",
        "lojas",
    }
    if not obrigatorias <= tabelas:
        return 0

    unidades_admin = _tabela_refletida(session, "fm_unidades_admin_v1")
    mapping = _tabela_refletida(session, _MAPPING_TABLE)

    rows = session.execute(
        select(
            unidades_admin.c.tenant_id,
            unidades_admin.c.unidade_id,
            unidades_admin.c.nome_fantasia,
        )
        .where(unidades_admin.c.ativa.is_(True))
        .order_by(
            unidades_admin.c.tenant_id,
            unidades_admin.c.unidade_id,
        )
    ).all()

    criados = 0
    for row in rows:
        existe = session.execute(
            select(mapping.c.loja_id)
            .where(mapping.c.tenant_id == row.tenant_id)
            .where(mapping.c.unidade_id == row.unidade_id)
            .where(mapping.c.ativo.is_(True))
        ).scalar_one_or_none()
        if existe is not None:
            continue
        garantir_loja_legada_para_escopo(
            session,
            tenant_id=str(row.tenant_id),
            unidade_id=str(row.unidade_id),
            nome_fantasia=str(row.nome_fantasia or row.unidade_id),
        )
        criados += 1

    return criados


def inserir_produto_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    valores: dict[str, Any],
) -> int:
    """Insere produto legado usando somente mapeamento canônico explícito."""

    table = _refletir_tabela_scoped(session, "produtos")

    if "id" not in table.c:
        raise ErroEscopoLojaLegada("tabela produtos sem chave primária id")

    payload = {
        chave: valor
        for chave, valor in valores.items()
        if chave in table.c
    }

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="produtos",
    )
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )
    payload["loja_id"] = _valor_loja_para_coluna(
        coluna_loja,
        loja_id,
    )

    resultado = session.execute(
        insert(table)
        .values(**payload)
        .returning(table.c.id)
    )

    return int(resultado.scalar_one())


def _refletir_tabela_scoped(
    session: Session,
    nome_tabela: str,
) -> Table:
    try:
        table = _tabela_refletida(session, nome_tabela)
    except NoSuchTableError as exc:
        raise ErroEscopoLojaLegada(
            f"tabela legada ausente ou inacessível: {nome_tabela}"
        ) from exc

    if "id" not in table.c:
        raise ErroEscopoLojaLegada(
            f"tabela {nome_tabela} sem chave primária id"
        )

    return table


def _exigir_coluna_loja(
    table: Table,
    *,
    nome_tabela: str,
):
    coluna = table.c.get("loja_id")

    if coluna is None:
        raise ErroEscopoLojaLegada(
            f"tabela {nome_tabela} sem loja_id; "
            "não é possível garantir isolamento por unidade"
        )

    return coluna


def _exigir_entidade_da_loja(
    session: Session,
    *,
    table: Table,
    entidade_id: int,
    loja_id: int,
    nome_entidade: str,
):
    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela=table.name,
    )

    stmt = (
        select(table)
        .where(table.c.id == entidade_id)
        .where(
            coluna_loja
            == _valor_loja_para_coluna(coluna_loja, loja_id)
        )
    )

    row = session.execute(stmt).first()

    if row is None:
        raise ErroEscopoLojaLegada(
            f"{nome_entidade} não pertence à loja "
            "da tenant/unidade autenticada"
        )

    return row


def listar_produtos_legados(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    produto_ids: tuple[int, ...] | None = None,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "produtos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="produtos",
    )

    stmt = (
        select(table)
        .where(
            coluna_loja
            == _valor_loja_para_coluna(coluna_loja, loja_id)
        )
        .order_by(table.c.id)
    )

    # O cardápio completo continua disponível para consultas de catálogo.
    # Checkout fornece IDs canônicos: restringir por id + loja explicitamente
    # mapeada no banco, NUNCA por um ID recebido como prova de autorização.
    if produto_ids is not None:
        stmt = stmt.where(table.c.id.in_(produto_ids))

    return session.execute(stmt).all()


def listar_insumos_legados(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )

    stmt = (
        select(table)
        .where(
            coluna_loja
            == _valor_loja_para_coluna(coluna_loja, loja_id)
        )
        .order_by(table.c.id)
    )

    return session.execute(stmt).all()


def contar_insumos_legados(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
) -> int:
    return len(
        listar_insumos_legados(
            session,
            tenant_id=tenant_id,
            unidade_id=unidade_id,
        )
    )


def inserir_insumo_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    valores: dict[str, Any],
) -> int:
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )

    if "dias_alerta_vencimento" in valores:
        if valores["dias_alerta_vencimento"] is None:
            raise ErroEscopoLojaLegada(
                "dias_alerta_vencimento não pode ser nulo"
            )
    else:
        valores = {**valores, "dias_alerta_vencimento": 15}

    payload = {
        chave: valor
        for chave, valor in valores.items()
        if chave in table.c
    }

    # O chamador nunca escolhe a loja.
    payload["loja_id"] = _valor_loja_para_coluna(
        coluna_loja,
        loja_id,
    )

    resultado = session.execute(
        insert(table)
        .values(**payload)
        .returning(table.c.id)
    )

    return int(resultado.scalar_one())


def inserir_ficha_tecnica_legada(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    produto_id: int,
    insumo_id: int,
    quantidade: Any,
) -> int:
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    produtos = _refletir_tabela_scoped(
        session,
        "produtos",
    )
    insumos = _refletir_tabela_scoped(
        session,
        "insumos",
    )
    fichas = _refletir_tabela_scoped(
        session,
        "fichas_tecnicas",
    )

    _exigir_entidade_da_loja(
        session,
        table=produtos,
        entidade_id=int(produto_id),
        loja_id=loja_id,
        nome_entidade="produto",
    )

    _exigir_entidade_da_loja(
        session,
        table=insumos,
        entidade_id=int(insumo_id),
        loja_id=loja_id,
        nome_entidade="insumo",
    )

    try:
        quantidade_valor = float(quantidade)
    except (TypeError, ValueError) as exc:
        raise ErroEscopoLojaLegada(
            "quantidade da ficha técnica inválida"
        ) from exc

    if quantidade_valor <= 0:
        raise ErroEscopoLojaLegada(
            "quantidade da ficha técnica deve ser positiva"
        )

    payload: dict[str, Any] = {
        "produto_id": int(produto_id),
        "insumo_id": int(insumo_id),
    }

    if "loja_id" in fichas.c:
        payload["loja_id"] = _valor_loja_para_coluna(
            fichas.c.loja_id,
            loja_id,
        )

    if "quantidade_utilizada" not in fichas.c:
        raise ErroEscopoLojaLegada(
            "fichas_tecnicas sem quantidade_utilizada canônica"
        )

    # Autoridade funcional atual.
    payload["quantidade_utilizada"] = quantidade_valor

    # Campo histórico do PostgreSQL real:
    # apenas espelho de compatibilidade, nunca autoridade.
    if "quantidade_usada" in fichas.c:
        payload["quantidade_usada"] = quantidade_valor

    resultado = session.execute(
        insert(fichas)
        .values(**payload)
        .returning(fichas.c.id)
    )

    return int(resultado.scalar_one())


def listar_fichas_produto_legadas(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    produto_id: int,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    produtos = _refletir_tabela_scoped(
        session,
        "produtos",
    )
    fichas = _refletir_tabela_scoped(
        session,
        "fichas_tecnicas",
    )
    insumos = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    # Antes de devolver qualquer ficha, prova que o produto
    # pertence à loja autenticada.
    _exigir_entidade_da_loja(
        session,
        table=produtos,
        entidade_id=int(produto_id),
        loja_id=loja_id,
        nome_entidade="produto",
    )

    stmt = select(fichas).where(
        fichas.c.produto_id == int(produto_id)
    )

    stmt = stmt.order_by(fichas.c.id)
    rows = session.execute(stmt).all()

    for row in rows:
        if "loja_id" in fichas.c:
            valor_ficha = row._mapping.get("loja_id")
            try:
                loja_ficha = int(str(valor_ficha).strip())
            except (TypeError, ValueError) as exc:
                raise ErroEscopoLojaLegada(
                    "ficha técnica sem loja derivada válida"
                ) from exc
            if loja_ficha != loja_id:
                raise ErroEscopoLojaLegada(
                    "ficha técnica não pertence à loja autenticada"
                )

        _exigir_entidade_da_loja(
            session,
            table=insumos,
            entidade_id=int(row.insumo_id),
            loja_id=loja_id,
            nome_entidade="insumo da ficha técnica",
        )

    return rows


def obter_insumo_por_nome_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    nome: str,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )

    nome_normalizado = str(nome).strip()

    if not nome_normalizado:
        raise ErroEscopoLojaLegada(
            "nome do insumo vazio"
        )

    stmt = (
        select(table)
        .where(
            coluna_loja
            == _valor_loja_para_coluna(coluna_loja, loja_id)
        )
        .where(table.c.nome == nome_normalizado)
        .order_by(table.c.id)
    )

    rows = session.execute(stmt).all()

    if not rows:
        return None

    if len(rows) != 1:
        raise ErroEscopoLojaLegada(
            "mais de um insumo com o mesmo nome "
            "na unidade autenticada"
        )

    return rows[0]


def obter_insumo_por_id_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    insumo_id: int,
    for_update: bool = False,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )
    table = _refletir_tabela_scoped(session, "insumos")
    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )
    stmt = (
        select(table)
        .where(table.c.id == int(insumo_id))
        .where(
            coluna_loja
            == _valor_loja_para_coluna(coluna_loja, loja_id)
        )
    )
    if for_update:
        stmt = stmt.with_for_update()

    rows = session.execute(stmt).all()
    if not rows:
        return None
    if len(rows) != 1:
        raise ErroEscopoLojaLegada(
            "insumo ambíguo no escopo tenant/unidade"
        )
    return rows[0]


def atualizar_insumo_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    insumo_id: int,
    valores: dict[str, Any],
) -> None:
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )

    _exigir_entidade_da_loja(
        session,
        table=table,
        entidade_id=int(insumo_id),
        loja_id=loja_id,
        nome_entidade="insumo",
    )

    payload = {
        chave: valor
        for chave, valor in valores.items()
        if chave in table.c
        and chave not in {"id", "loja_id"}
    }

    if not payload:
        return

    resultado = cast(
        CursorResult[Any],
        session.execute(
            table.update()
            .where(table.c.id == int(insumo_id))
            .where(
                coluna_loja
                == _valor_loja_para_coluna(coluna_loja, loja_id)
            )
            .values(**payload)
        ),
    )

    if resultado.rowcount != 1:
        raise ErroEscopoLojaLegada(
            "atualização de insumo não atingiu "
            "exatamente um registro da unidade"
        )


def excluir_insumo_legado(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    insumo_id: int,
) -> None:
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    table = _refletir_tabela_scoped(
        session,
        "insumos",
    )

    coluna_loja = _exigir_coluna_loja(
        table,
        nome_tabela="insumos",
    )

    _exigir_entidade_da_loja(
        session,
        table=table,
        entidade_id=int(insumo_id),
        loja_id=loja_id,
        nome_entidade="insumo",
    )

    resultado = cast(
        CursorResult[Any],
        session.execute(
            table.delete()
            .where(table.c.id == int(insumo_id))
            .where(
                coluna_loja
                == _valor_loja_para_coluna(coluna_loja, loja_id)
            )
        ),
    )

    if resultado.rowcount != 1:
        raise ErroEscopoLojaLegada(
            "exclusão de insumo não atingiu "
            "exatamente um registro da unidade"
        )


def obter_produto_por_id_legado(
    session,
    *,
    tenant_id: str,
    unidade_id: str,
    produto_id: int,
):
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )

    produtos = _refletir_tabela_scoped(session, "produtos")
    _exigir_coluna_loja(
        produtos,
        nome_tabela="produtos",
    )

    stmt = (
        produtos.select()
        .where(produtos.c.id == int(produto_id))
        .where(
            produtos.c.loja_id
            == _valor_loja_para_coluna(
                produtos.c.loja_id,
                loja_id,
            )
        )
    )

    rows = session.execute(stmt).all()

    if not rows:
        return None

    if len(rows) != 1:
        raise ErroEscopoLojaLegada(
            "Produto ambíguo no escopo tenant/unidade."
        )

    return rows[0]


def recalcular_cmv_produtos_legados(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
) -> int:
    """Recalcula CMV somente para produtos e insumos da loja autenticada."""

    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )
    produtos = _refletir_tabela_scoped(session, "produtos")
    fichas = _refletir_tabela_scoped(session, "fichas_tecnicas")
    insumos = _refletir_tabela_scoped(session, "insumos")
    coluna_produto_loja = _exigir_coluna_loja(
        produtos,
        nome_tabela="produtos",
    )

    produtos_scoped = session.execute(
        select(produtos).where(
            coluna_produto_loja
            == _valor_loja_para_coluna(
                coluna_produto_loja,
                loja_id,
            )
        )
    ).all()

    for produto in produtos_scoped:
        cmv = 0.0
        fichas_produto = session.execute(
            select(fichas).where(
                fichas.c.produto_id == int(produto.id)
            )
        ).all()
        for ficha in fichas_produto:
            insumo = _exigir_entidade_da_loja(
                session,
                table=insumos,
                entidade_id=int(ficha.insumo_id),
                loja_id=loja_id,
                nome_entidade="insumo da ficha técnica",
            )
            cmv += float(ficha.quantidade_utilizada) * float(
                insumo.custo_unitario or 0.0
            )

        valores: dict[str, Any] = {}
        if "custo_total_cmv" in produtos.c:
            valores["custo_total_cmv"] = round(cmv, 2)
        preco = float(produto.preco_venda or 0.0)
        if "margem_exibicao" in produtos.c and preco > 0:
            valores["margem_exibicao"] = f"{((preco - cmv) / preco) * 100:.1f}%"
        if valores:
            session.execute(
                produtos.update()
                .where(produtos.c.id == int(produto.id))
                .where(
                    coluna_produto_loja
                    == _valor_loja_para_coluna(
                        coluna_produto_loja,
                        loja_id,
                    )
                )
                .values(**valores)
            )

    return len(produtos_scoped)


def listar_fichas_por_insumos_legadas(
    session: Session,
    *,
    tenant_id: str,
    unidade_id: str,
    insumo_ids: Sequence[int],
) -> list[dict[str, Any]]:
    """Fichas técnicas da loja autenticada que usam algum dos insumos informados.

    Produto e insumo são filtrados pela loja derivada da tenant/unidade; nada de
    outra unidade entra no resultado, mesmo que exista ficha cruzada no legado.
    """
    if not insumo_ids:
        return []
    loja_id = resolver_loja_id_legada(
        session,
        tenant_id=tenant_id,
        unidade_id=unidade_id,
    )
    produtos = _refletir_tabela_scoped(session, "produtos")
    fichas = _refletir_tabela_scoped(session, "fichas_tecnicas")
    insumos = _refletir_tabela_scoped(session, "insumos")
    coluna_produto = _exigir_coluna_loja(produtos, nome_tabela="produtos")
    coluna_insumo = _exigir_coluna_loja(insumos, nome_tabela="insumos")
    colunas = [
        produtos.c.id.label("produto_id"),
        produtos.c.nome.label("produto_nome"),
        fichas.c.insumo_id.label("insumo_id"),
        fichas.c.quantidade_utilizada.label("quantidade"),
    ]
    if "preco_venda" in produtos.c:
        colunas.append(produtos.c.preco_venda.label("preco"))
    elif "preco" in produtos.c:
        colunas.append(produtos.c.preco.label("preco"))
    stmt = (
        select(*colunas)
        .select_from(
            fichas.join(produtos, produtos.c.id == fichas.c.produto_id).join(
                insumos, insumos.c.id == fichas.c.insumo_id
            )
        )
        .where(coluna_produto == _valor_loja_para_coluna(coluna_produto, loja_id))
        .where(coluna_insumo == _valor_loja_para_coluna(coluna_insumo, loja_id))
        .where(fichas.c.insumo_id.in_([int(item) for item in insumo_ids]))
        .order_by(produtos.c.id, fichas.c.id)
    )
    return [dict(row._mapping) for row in session.execute(stmt).all()]
