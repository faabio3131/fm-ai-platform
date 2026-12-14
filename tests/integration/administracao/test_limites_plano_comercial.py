"""Limites quantitativos do plano Kordena: unidades e usuários.

Regra FM: todos os planos têm todas as funções; muda só o volume. Os volumes
vêm da projeção local de entitlement publicada pela Plataforma Comercial.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from application.administracao_proprietario import (
    AplicacaoAdministracaoProprietarioV1,
)
from application import commercial_plan_limits
from application.commercial_plan_limits import LimitePlanoExcedido
from core.administracao import UnidadeAdministrativa
from core.seguranca.permissoes import Papel
from infra.comercial.entitlement_orm import KordenaEntitlementProjectionORM
from infra.comercial.modelos_orm import FMProductAccountORM
from infra.seguranca.adaptador_sqlalchemy import RepositorioIdentidadesSQLAlchemy
from migrations.runner import run_migrations

AGORA = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
TENANT = "tenant-limites"
MATRIZ = "matriz-limites"


def _engine() -> Engine:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    run_migrations(engine)
    return engine


def _capability(limit: str | None, unit: str) -> dict[str, object]:
    return {"enabled": True, "limit_value": limit, "limit_unit": unit, "config": {}}


def _plano(
    factory,
    *,
    units: str | None,
    users: str | None,
    plan_code: str | None = "KORDENA_PLAN_A",
    capabilities: dict[str, object] | None = None,
) -> None:
    caps = (
        capabilities
        if capabilities is not None
        else {
            "units.max": _capability(units, "units"),
            "users.max": _capability(users, "users"),
        }
    )
    with factory() as session:
        session.add(
            FMProductAccountORM(
                product_account_id="pa-limites",
                fm_customer_id="cust-limites",
                product_code="KORDENA",
                product_tenant_id=TENANT,
                status="active",
                created_by="tests",
                updated_by="tests",
                version=1,
            )
        )
        session.add(
            KordenaEntitlementProjectionORM(
                tenant_id=TENANT,
                product_account_id="pa-limites",
                revision=1,
                commercial_state="subscription_active",
                plan_code=plan_code,
                plan_version_id="pv-limites" if plan_code else None,
                access_mode="full",
                capabilities_json=caps,
                effective_from=AGORA - timedelta(days=1),
                valid_until=AGORA + timedelta(days=30),
                last_synced_at=AGORA,
            )
        )
        session.commit()


def _bootstrap():
    engine = _engine()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        identidade = RepositorioIdentidadesSQLAlchemy(session).criar_usuario(
            email="dono-limites@example.test",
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
    contexto = identidade.contexto(origem="tests.limites", solicitado_em=AGORA)
    app.registrar_acesso(contexto=contexto)
    return factory, app, contexto


def _unidade(codigo: str, *, ativa: bool = True) -> UnidadeAdministrativa:
    return UnidadeAdministrativa(
        tenant_id=TENANT,
        unidade_id=f"unidade-{codigo}",
        codigo=codigo,
        nome_fantasia=f"Unidade {codigo}",
        tipo="filial",
        ativa=ativa,
    )


def _criar_usuario(app, contexto, n: int):
    return app.criar_usuario(
        contexto=contexto,
        email=f"equipe-{n}@example.test",
        password="senha-equipe-limites-segura",
        unidade_padrao_id=MATRIZ,
        papeis=(Papel.ATENDIMENTO,),
        unidades_permitidas=(MATRIZ,),
    )


def test_plano_com_uma_unidade_recusa_segunda_unidade() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users="3")

    with pytest.raises(LimitePlanoExcedido) as erro:
        app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))

    assert erro.value.capability_key == "units.max"
    assert erro.value.limite == 1
    assert erro.value.em_uso == 1


def test_rede_aceita_ate_tres_unidades_ativas() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="3", users=None)

    app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))
    app.criar_unidade(contexto=contexto, unidade=_unidade("U3"))
    with pytest.raises(LimitePlanoExcedido):
        app.criar_unidade(contexto=contexto, unidade=_unidade("U4"))


def test_unidade_inativa_nao_ocupa_vaga_mas_reativar_exige_vaga() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users="3")

    inativa = app.criar_unidade(contexto=contexto, unidade=_unidade("U2", ativa=False))
    assert inativa.ativa is False

    reativada = UnidadeAdministrativa(
        tenant_id=TENANT,
        unidade_id=inativa.unidade_id,
        codigo=inativa.codigo,
        nome_fantasia=inativa.nome_fantasia,
        tipo=inativa.tipo,
        ativa=True,
    )
    with pytest.raises(LimitePlanoExcedido):
        app.atualizar_unidade(
            contexto=contexto,
            unidade=reativada,
            versao_esperada=inativa.versao,
        )


def test_essencial_aceita_tres_usuarios_e_recusa_o_quarto() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users="3")

    _criar_usuario(app, contexto, 1)
    _criar_usuario(app, contexto, 2)
    with pytest.raises(LimitePlanoExcedido) as erro:
        _criar_usuario(app, contexto, 3)

    assert erro.value.capability_key == "users.max"
    assert erro.value.limite == 3
    assert erro.value.em_uso == 3


def test_reativar_usuario_respeita_limite() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users="2")

    usuario = _criar_usuario(app, contexto, 1)
    app.atualizar_usuario(
        contexto=contexto,
        usuario_id=usuario.usuario_id,
        papeis=(Papel.ATENDIMENTO,),
        unidades_permitidas=(MATRIZ,),
        unidade_padrao_id=MATRIZ,
        ativo=False,
        acesso_admin_sensivel=False,
    )
    _criar_usuario(app, contexto, 2)
    with pytest.raises(LimitePlanoExcedido):
        app.atualizar_usuario(
            contexto=contexto,
            usuario_id=usuario.usuario_id,
            papeis=(Papel.ATENDIMENTO,),
            unidades_permitidas=(MATRIZ,),
            unidade_padrao_id=MATRIZ,
            ativo=True,
            acesso_admin_sensivel=False,
        )


def test_usuarios_ilimitados_quando_limite_nulo() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users=None)

    for n in range(1, 12):
        _criar_usuario(app, contexto, n)


def test_tenant_legado_sem_conta_comercial_nao_recebe_limite() -> None:
    _factory, app, contexto = _bootstrap()

    app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))
    _criar_usuario(app, contexto, 1)


def test_conta_sem_plano_publicado_nao_recebe_limite() -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units=None, users=None, plan_code=None, capabilities={})

    app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))


def test_plano_sem_capability_falha_fechado() -> None:
    factory, app, contexto = _bootstrap()
    _plano(
        factory,
        units=None,
        users=None,
        capabilities={"users.max": _capability("3", "users")},
    )

    with pytest.raises(LimitePlanoExcedido) as erro:
        app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))
    assert erro.value.motivo == "plano_capability_ausente"


def test_chave_de_emergencia_desliga_limites(monkeypatch) -> None:
    factory, app, contexto = _bootstrap()
    _plano(factory, units="1", users="3")
    monkeypatch.setenv("FM_COMMERCIAL_PLAN_LIMITS_ENFORCEMENT", "0")

    app.criar_unidade(contexto=contexto, unidade=_unidade("U2"))


@pytest.mark.parametrize("modulo,funcao", [
    ("http_api.admin_usuarios", "_erro_usuario"),
    ("http_api.admin_empresa", "_erro_cadastro"),
])
def test_api_responde_409_com_limite_e_uso(modulo: str, funcao: str) -> None:
    import importlib
    import json

    mapear = getattr(importlib.import_module(modulo), funcao)
    resposta = mapear(
        LimitePlanoExcedido(capability_key="users.max", limite=3, em_uso=3)
    )

    assert resposta.status_code == 409
    assert json.loads(resposta.body) == {
        "erro": "plano.limite_excedido",
        "motivo": "plano_limite_excedido",
        "capability_key": "users.max",
        "limite": 3,
        "em_uso": 3,
    }


def test_limites_contam_uso_depois_do_bloqueio_da_projecao(monkeypatch) -> None:
    factory = sessionmaker(bind=_engine(), expire_on_commit=False)
    for capability_key in ("units.max", "users.max"):
        ordem: list[str] = []

        def resolver(_session, *, tenant_id, capability_key, bloquear=True):
            assert tenant_id == TENANT
            assert bloquear
            ordem.append("bloqueio_da_projecao")
            return commercial_plan_limits.LimitePlanoResolvido(
                capability_key=capability_key,
                aplicado=True,
                limite=3,
                motivo="plan_limit_applied",
            )

        def contar() -> int:
            assert ordem == ["bloqueio_da_projecao"]
            ordem.append("contagem_fresca")
            return 3

        monkeypatch.setattr(commercial_plan_limits, "resolver_limite", resolver)
        with factory() as session, pytest.raises(LimitePlanoExcedido) as erro:
            commercial_plan_limits.exigir_capacidade_quantitativa(
                session,
                tenant_id=TENANT,
                capability_key=capability_key,
                obter_em_uso=contar,
            )
        assert erro.value.em_uso == 3
        assert ordem == ["bloqueio_da_projecao", "contagem_fresca"]
