"""PicPay OAuth credentials from tenant+unit Vault, never from web client."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.pagamentos.picpay import AdapterPicPay, ConfiguracaoPicPay, ErroPicPay
from infra.integracoes.repositorio_sqlalchemy import (
    RepositorioConfiguracoesExternasSQLAlchemy,
)
from infra.seguranca.modelos_orm import CredencialReferenciaORM
from infra.seguranca.segredos_orm import SegredoIntegracaoORM
from infra.seguranca.segredos_sqlalchemy import EncryptedSQLAlchemySecretStore


class PicPayAdapterFactory:
    def __init__(self, builder=None):
        self.builder = builder or AdapterPicPay

    def construir(
        self, *, session: Session, tenant_id: str,
        unidade_id: str, servico: str = "pagamentos.pix",
    ) -> AdapterPicPay:
        if servico != "pagamentos.pix":
            raise ErroPicPay("picpay_servico_nao_suportado")
        configs = [
            c for c in RepositorioConfiguracoesExternasSQLAlchemy(session).listar(
                tenant_id=tenant_id, unidade_id=unidade_id
            ) if c.servico == servico and c.provedor == "picpay" and c.habilitada
        ]
        if len(configs) != 1:
            raise ErroPicPay("picpay_configuracao_unica_necessaria")
        cfg = configs[0]
        if cfg.ambiente.value == "producao" and (
            not cfg.homologada or not cfg.evidencia_homologacao_ref
        ):
            raise ErroPicPay("picpay_producao_sem_homologacao")
        if cfg.ambiente.value not in {"producao", "homologacao", "sandbox"}:
            raise ErroPicPay("picpay_ambiente_invalido")
        vault = EncryptedSQLAlchemySecretStore(session)
        creds = cfg.credenciais

        def resolve(role: str) -> str:
            purpose = creds.get(role)
            if not purpose:
                raise ErroPicPay("picpay_credencial_nao_configurada")
            record = session.scalar(
                select(CredencialReferenciaORM).where(
                    CredencialReferenciaORM.tenant_id == tenant_id,
                    CredencialReferenciaORM.unidade_id == unidade_id,
                    CredencialReferenciaORM.provedor == "picpay",
                    CredencialReferenciaORM.finalidade == purpose,
                    CredencialReferenciaORM.ativa.is_(True),
                ).order_by(CredencialReferenciaORM.versao.desc()).limit(1)
            )
            if record is None or not record.referencia.startswith("vault:"):
                raise ErroPicPay("picpay_credencial_nao_configurada")
            owner = session.scalar(
                select(SegredoIntegracaoORM).where(
                    SegredoIntegracaoORM.referencia == record.referencia,
                    SegredoIntegracaoORM.tenant_id == tenant_id,
                    SegredoIntegracaoORM.unidade_id == unidade_id,
                    SegredoIntegracaoORM.provedor == "picpay",
                    SegredoIntegracaoORM.finalidade == purpose,
                )
            )
            if owner is None:
                raise ErroPicPay("picpay_vault_escopo_divergente")
            return vault.resolve(record.referencia).reveal()
        return self.builder(ConfiguracaoPicPay(
            client_id=resolve("client_id"), client_secret=resolve("client_secret"),
            webhook_token=resolve("webhook_token"),
            ambiente="producao" if cfg.ambiente.value == "producao" else "sandbox",
        ))
