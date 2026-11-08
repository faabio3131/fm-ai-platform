"""Pagar.me V5 runtime sourced from tenant/unit Vault and commercial config."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.pagamentos.pagarme import AdapterPagarMe, ConfiguracaoPagarMe, ErroPagarMe
from infra.integracoes.repositorio_sqlalchemy import (
    RepositorioConfiguracoesExternasSQLAlchemy,
)
from infra.seguranca.modelos_orm import CredencialReferenciaORM
from infra.seguranca.segredos_orm import SegredoIntegracaoORM
from infra.seguranca.segredos_sqlalchemy import EncryptedSQLAlchemySecretStore


class PagarMeAdapterFactory:
    def __init__(self, builder=None):
        self.builder = builder or AdapterPagarMe

    def construir(self, *, session: Session, tenant_id: str,
                  unidade_id: str, servico: str) -> AdapterPagarMe:
        if servico not in {"pagamentos.pix", "pagamentos.cartao"}:
            raise ErroPagarMe("pagarme_servico_invalido")
        configs = [
            c for c in RepositorioConfiguracoesExternasSQLAlchemy(session).listar(
                tenant_id=tenant_id, unidade_id=unidade_id,
            ) if c.servico == servico and c.provedor == "pagarme" and c.habilitada
        ]
        if len(configs) != 1:
            raise ErroPagarMe("pagarme_configuracao_unica_necessaria")
        config = configs[0]
        if config.ambiente.value == "producao" and (
            not config.homologada or not config.evidencia_homologacao_ref
        ):
            raise ErroPagarMe("pagarme_nao_homologado")
        vault = EncryptedSQLAlchemySecretStore(session)

        def resolve(role: str) -> str:
            purpose = config.credenciais.get(role)
            if not purpose:
                raise ErroPagarMe(f"pagarme_credencial_{role}_ausente")
            record = session.scalar(
                select(CredencialReferenciaORM).where(
                    CredencialReferenciaORM.tenant_id == tenant_id,
                    CredencialReferenciaORM.unidade_id == unidade_id,
                    CredencialReferenciaORM.provedor == "pagarme",
                    CredencialReferenciaORM.finalidade == purpose,
                    CredencialReferenciaORM.ativa.is_(True),
                ).order_by(CredencialReferenciaORM.versao.desc()).limit(1)
            )
            if record is None or not record.referencia.startswith("vault:"):
                raise ErroPagarMe(f"pagarme_credencial_{role}_ausente")
            owner = session.scalar(
                select(SegredoIntegracaoORM).where(
                    SegredoIntegracaoORM.referencia == record.referencia,
                    SegredoIntegracaoORM.tenant_id == tenant_id,
                    SegredoIntegracaoORM.unidade_id == unidade_id,
                    SegredoIntegracaoORM.provedor == "pagarme",
                    SegredoIntegracaoORM.finalidade == purpose,
                )
            )
            if owner is None:
                raise ErroPagarMe("pagarme_credencial_escopo_divergente")
            return vault.resolve(record.referencia).reveal()

        return self.builder(ConfiguracaoPagarMe(
            api_key=resolve("api_key"),
            webhook_token=resolve("webhook_token"),
            ambiente="producao" if config.ambiente.value == "producao" else "sandbox",
        ))
