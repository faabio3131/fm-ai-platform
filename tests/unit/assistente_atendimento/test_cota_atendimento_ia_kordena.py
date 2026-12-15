"""Cota mensal de atendimentos de IA do plano Kordena (``ai.attendances.monthly``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from application.assistente_channel_runtime import RuntimeCanalWhatsAppV1
from application.kordena_cota_atendimento_ia import (
    registrar_atendimento_ia,
    uso_atendimentos_ia_mes,
)
from core.assistente_atendimento.atendimento_modelos import EstadoAtendimento
from core.integracoes.provedores import MensagemWhatsAppEntrada
from infra.comercial.entitlement_orm import KordenaEntitlementProjectionORM
from infra.comercial.modelos_orm import FMProductAccountORM
from infra.kordena_uso_ia_tabelas import ALERTAS_USO_IA, ATENDIMENTOS_IA
from migrations.runner import run_migrations
from tests.unit.assistente_atendimento.test_channel_runtime_f4f import (
    MetaFake,
    RuntimeFake,
)

TENANT = "tenant-cota-ia"
UNIDADE = "unidade-cota-ia"
# 15/12/2026 12:00 em São Paulo.
AGORA = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)


def _factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    run_migrations(engine)
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


def _plano(factory, *, cota: str | None, com_capability: bool = True) -> None:
    caps = (
        {
            "ai.attendances.monthly": {
                "enabled": True,
                "limit_value": cota,
                "limit_unit": "attendances",
                "config": {},
            }
        }
        if com_capability
        else {}
    )
    with factory() as session:
        session.add(
            FMProductAccountORM(
                product_account_id="pa-cota-ia",
                fm_customer_id="cust-cota-ia",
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
                product_account_id="pa-cota-ia",
                revision=1,
                commercial_state="subscription_active",
                plan_code="KORDENA_PLAN_A",
                plan_version_id="pv-cota-ia",
                access_mode="full",
                capabilities_json=caps,
                effective_from=AGORA - timedelta(days=30),
                valid_until=AGORA + timedelta(days=60),
                last_synced_at=AGORA,
            )
        )
        session.commit()


def _registrar(factory, *, cliente: str, mensagem: str, agora: datetime = AGORA):
    with factory() as session:
        decisao = registrar_atendimento_ia(
            session,
            tenant_id=TENANT,
            unidade_id=UNIDADE,
            sender_hash=f"hash-{cliente}",
            mensagem_id=mensagem,
            agora=agora,
        )
        session.commit()
    return decisao


def _contar(engine, tabela) -> int:
    with Session(engine) as session:
        return int(session.scalar(select(func.count()).select_from(tabela)))


def test_mesmo_cliente_em_24h_conta_um_atendimento() -> None:
    engine, factory = _factory()
    _plano(factory, cota="500")

    primeira = _registrar(factory, cliente="ana", mensagem="m1")
    segunda = _registrar(
        factory, cliente="ana", mensagem="m2", agora=AGORA + timedelta(hours=23)
    )
    depois = _registrar(
        factory, cliente="ana", mensagem="m3", agora=AGORA + timedelta(hours=25)
    )

    assert primeira.liberado and primeira.novo_atendimento and primeira.em_uso == 1
    assert segunda.liberado and not segunda.novo_atendimento
    assert depois.liberado and depois.novo_atendimento and depois.em_uso == 2
    assert _contar(engine, ATENDIMENTOS_IA) == 2


def test_reenvio_da_mesma_mensagem_nao_conta_de_novo() -> None:
    engine, factory = _factory()
    _plano(factory, cota="500")

    _registrar(factory, cliente="ana", mensagem="m1")
    _registrar(
        factory, cliente="ana", mensagem="m1", agora=AGORA + timedelta(hours=30)
    )

    assert _contar(engine, ATENDIMENTOS_IA) == 1


def test_alerta_80_e_100_por_mes_uma_vez_cada() -> None:
    engine, factory = _factory()
    _plano(factory, cota="10")

    alertas: dict[int, tuple[str, ...]] = {}
    for n in range(1, 11):
        decisao = _registrar(factory, cliente=f"c{n}", mensagem=f"m{n}")
        assert decisao.liberado
        if decisao.alertas_emitidos:
            alertas[n] = decisao.alertas_emitidos

    assert alertas == {8: ("80",), 10: ("100",)}
    assert _contar(engine, ALERTAS_USO_IA) == 2


def test_cota_esgotada_bloqueia_ia_para_cliente_novo_mas_nao_para_atendimento_aberto() -> None:
    _engine, factory = _factory()
    _plano(factory, cota="2")

    _registrar(factory, cliente="ana", mensagem="m1")
    _registrar(factory, cliente="bia", mensagem="m2")
    novo = _registrar(factory, cliente="caio", mensagem="m3")
    aberto = _registrar(
        factory, cliente="ana", mensagem="m4", agora=AGORA + timedelta(hours=2)
    )

    assert novo.liberado is False
    assert novo.motivo == "cota_atendimentos_ia_esgotada"
    assert (novo.limite, novo.em_uso) == (2, 2)
    assert aberto.liberado is True


def test_mes_novo_zera_a_contagem() -> None:
    _engine, factory = _factory()
    _plano(factory, cota="1")

    _registrar(factory, cliente="ana", mensagem="m1")
    assert _registrar(factory, cliente="bia", mensagem="m2").liberado is False
    # 1/1/2027 00:30 em São Paulo.
    janeiro = datetime(2027, 1, 1, 3, 30, tzinfo=UTC)
    assert _registrar(factory, cliente="bia", mensagem="m3", agora=janeiro).liberado


def test_tenant_sem_conta_comercial_segue_sem_contagem() -> None:
    engine, factory = _factory()

    decisao = _registrar(factory, cliente="ana", mensagem="m1")

    assert decisao.liberado is True
    assert _contar(engine, ATENDIMENTOS_IA) == 0


def test_plano_sem_capability_falha_fechado() -> None:
    _engine, factory = _factory()
    _plano(factory, cota=None, com_capability=False)

    decisao = _registrar(factory, cliente="ana", mensagem="m1")

    assert decisao.liberado is False
    assert decisao.motivo == "plano_capability_ausente"


def test_uso_do_mes_para_o_painel() -> None:
    _engine, factory = _factory()
    _plano(factory, cota="2")
    _registrar(factory, cliente="ana", mensagem="m1")
    _registrar(factory, cliente="bia", mensagem="m2")

    with factory() as session:
        uso = uso_atendimentos_ia_mes(session, tenant_id=TENANT, agora=AGORA)

    assert uso.periodo == "2026-12"
    assert (uso.aplicado, uso.limite, uso.em_uso) == (True, 2, 2)
    assert uso.alertas == ("80", "100")


class RuntimeContador(RuntimeFake):
    def __init__(self) -> None:
        super().__init__()
        self.interpretacoes = 0

    def interpretar_texto(self, **kwargs):
        self.interpretacoes += 1
        return super().interpretar_texto(**kwargs)


def _mensagem(mensagem_id: str, telefone: str) -> MensagemWhatsAppEntrada:
    return MensagemWhatsAppEntrada(
        mensagem_id=mensagem_id,
        remetente=telefone,
        tipo="text",
        timestamp="1",
        texto="Quero um produto",
    )


def test_canal_whatsapp_passa_para_pessoa_sem_chamar_ia_quando_cota_acaba(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FM_AI_SECRET_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    _engine, factory = _factory()
    _plano(factory, cota="1")
    runtime = RuntimeContador()
    meta = MetaFake()
    canal = RuntimeCanalWhatsAppV1(factory, runtime=runtime)

    primeiro = canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_mensagem("wamid-a", "5511900000001"),
        adapter=meta,
    )
    segundo = canal.processar_mensagem(
        tenant_id=TENANT,
        unidade_id=UNIDADE,
        mensagem=_mensagem("wamid-b", "5511900000002"),
        adapter=meta,
    )

    assert primeiro.handoff is False
    assert runtime.interpretacoes == 1
    assert segundo.handoff is True
    assert segundo.estado == EstadoAtendimento.HANDOFF_HUMANO.value
    assert "pessoa da equipe" in meta.envios[-1]["texto"]
