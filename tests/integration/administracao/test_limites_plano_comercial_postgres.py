"""Limites do plano Kordena sob concorrência real no PostgreSQL.

Dois pedidos simultâneos de criação não podem ultrapassar o limite do plano:
a vaga é contada depois de travar a projeção de entitlement, na mesma
transação. Roda só com FM_AI_SD1D_POSTGRES_URL (banco descartável).
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from application.administracao_proprietario import (
    AplicacaoAdministracaoProprietarioV1,
)
from application.commercial_plan_limits import LimitePlanoExcedido
from core.seguranca.permissoes import Papel
from infra.administracao.repositorio_sqlalchemy import (
    RepositorioAdministracaoSQLAlchemy,
)
from infra.comercial.modelos_orm import FMCustomerORM
from infra.seguranca.adaptador_sqlalchemy import RepositorioIdentidadesSQLAlchemy
from migrations.runner import run_migrations
from tests.integration.administracao.test_limites_plano_comercial import (
    AGORA,
    MATRIZ,
    TENANT,
    _criar_usuario,
    _plano,
    _unidade,
)

_DATABASE_URL = os.getenv("FM_AI_SD1D_POSTGRES_URL", "")

pytestmark = pytest.mark.skipif(
    not _DATABASE_URL,
    reason="FM_AI_SD1D_POSTGRES_URL nao configurada",
)


@contextmanager
def _schema_engine() -> Iterator[Engine]:
    schema = f"limites_{uuid.uuid4().hex[:12]}"
    admin = create_engine(_DATABASE_URL, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _DATABASE_URL,
        future=True,
        pool_size=5,
        connect_args={"options": f"-csearch_path={schema}"},
    )
    try:
        run_migrations(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _cliente(factory) -> None:
    # No PostgreSQL a chave estrangeira da conta exige o cliente comercial.
    with factory() as session:
        session.add(
            FMCustomerORM(
                fm_customer_id="cust-limites",
                customer_code="CUST-LIMITES",
                display_name="Cliente limites",
                status="active",
                account_class="internal_test",
                primary_contact_email="cliente-limites@example.test",
                created_by="tests",
                updated_by="tests",
                version=1,
            )
        )
        session.commit()


def _bootstrap(engine: Engine):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    _cliente(factory)
    with factory() as session:
        identidade = RepositorioIdentidadesSQLAlchemy(session).criar_usuario(
            email="dono-limites-pg@example.test",
            password="senha-dono-limites-segura",
            admin_pin="472839",
            tenant_id=TENANT,
            unidade_padrao_id=MATRIZ,
            papeis=(Papel.ADMINISTRADOR,),
            unidades_permitidas=(MATRIZ,),
            acesso_admin_sensivel=True,
        )
        session.commit()
    app = AplicacaoAdministracaoProprietarioV1(factory)
    contexto = identidade.contexto(origem="tests.limites.pg", solicitado_em=AGORA)
    app.registrar_acesso(contexto=contexto)
    return factory, app, contexto


def _em_paralelo(acoes: list[Callable[[], object]]) -> tuple[int, int]:
    barreira = threading.Barrier(len(acoes))
    ok: list[object] = []
    recusas: list[LimitePlanoExcedido] = []
    outros: list[BaseException] = []
    trava = threading.Lock()

    def rodar(acao: Callable[[], object]) -> None:
        barreira.wait()
        try:
            resultado = acao()
        except LimitePlanoExcedido as erro:
            with trava:
                recusas.append(erro)
        except BaseException as erro:  # noqa: BLE001 - reportado no assert
            with trava:
                outros.append(erro)
        else:
            with trava:
                ok.append(resultado)

    threads = [threading.Thread(target=rodar, args=(acao,)) for acao in acoes]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not outros, outros
    return len(ok), len(recusas)


def test_duas_unidades_ao_mesmo_tempo_nao_passam_do_limite() -> None:
    with _schema_engine() as engine:
        factory, app, contexto = _bootstrap(engine)
        _plano(factory, units="2", users="3")

        sucessos, recusas = _em_paralelo(
            [
                lambda: app.criar_unidade(contexto=contexto, unidade=_unidade("U2")),
                lambda: app.criar_unidade(contexto=contexto, unidade=_unidade("U3")),
            ]
        )

        assert (sucessos, recusas) == (1, 1)
        with factory() as session:
            ativas = len(
                RepositorioAdministracaoSQLAlchemy(session).listar_unidades(
                    tenant_id=TENANT,
                    incluir_inativas=False,
                )
            )
        assert ativas == 2


def test_dois_usuarios_ao_mesmo_tempo_nao_passam_do_limite() -> None:
    with _schema_engine() as engine:
        factory, app, contexto = _bootstrap(engine)
        _plano(factory, units="1", users="2")

        sucessos, recusas = _em_paralelo(
            [
                lambda: _criar_usuario(app, contexto, 1),
                lambda: _criar_usuario(app, contexto, 2),
            ]
        )

        assert (sucessos, recusas) == (1, 1)
