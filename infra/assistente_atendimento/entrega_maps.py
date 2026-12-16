"""Cotação comercial de entrega do Assistente usando Delivery + Google Maps existentes."""

from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from core.assistente_atendimento.atendimento_modelos import CotacaoEntregaAtendimento
from core.assistente_atendimento.erros import ErroAssistenteAtendimento
from core.delivery.erros import ErroDelivery
from core.delivery.modelos import EnderecoDelivery, cep_normalizado
from core.delivery.servicos import _area_para_cep
from core.integracoes.google_maps import ErroGoogleMaps
from core.integracoes.modelos import ErroConfiguracaoServico
from core.integracoes.platform_scope import (
    FM_PLATFORM_TENANT_ID,
    FM_PLATFORM_UNIT_ID,
)
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.segredos import SecretStore
from infra.delivery.alcance_sqlalchemy import obter_alcance
from infra.delivery.politica_sqlalchemy import RepositorioPoliticaEntregaSQLAlchemy
from infra.integracoes.fabrica_adapters import FabricaAdaptersExternos
from infra.integracoes.repositorio_sqlalchemy import (
    RepositorioConfiguracoesExternasSQLAlchemy,
)


def _configuracao_maps_id(
    session: Session,
    *,
    contexto: ContextoExecucao,
) -> str:
    """Resolve o Google Maps gerenciado pela plataforma (Command/FM).

    A loja não configura nem homologa Maps (``PLATFORM_MANAGED``; a API
    da loja bloqueia com 403), então procurar só no tenant/unidade da
    loja travava a cotação mesmo com a plataforma homologada. Regra
    espelha ``FabricaAdaptersExternos._config_plataforma_ou_legado``:
    existindo configuração ``mapas/google_maps`` no escopo da
    plataforma, ela é a única autoridade — desabilitada ou não
    homologada falha fechado, sem fallback silencioso para a loja.
    Sem configuração na plataforma, vale a legada da loja durante a
    migração.
    """
    repo = RepositorioConfiguracoesExternasSQLAlchemy(session)

    def _maps(tenant_id: str, unidade_id: str) -> list:
        return [
            config
            for config in repo.listar(
                tenant_id=tenant_id,
                unidade_id=unidade_id,
            )
            if config.servico == "mapas"
            and config.provedor == "google_maps"
        ]

    plataforma = _maps(FM_PLATFORM_TENANT_ID, FM_PLATFORM_UNIT_ID)
    if plataforma:
        candidatas = [
            config
            for config in plataforma
            if config.habilitada and config.homologada
        ]
    elif (contexto.tenant_id, contexto.unidade_id) == (
        FM_PLATFORM_TENANT_ID,
        FM_PLATFORM_UNIT_ID,
    ):
        candidatas = []
    else:
        candidatas = [
            config
            for config in _maps(contexto.tenant_id, contexto.unidade_id)
            if config.habilitada and config.homologada
        ]
    if not candidatas:
        raise ErroConfiguracaoServico("google_maps_nao_homologado_no_escopo")
    if len(candidatas) != 1:
        raise ErroConfiguracaoServico("google_maps_configuracao_ambigua")
    return candidatas[0].configuracao_id


def _exigir_numero_entrega_confirmado(endereco_texto: str, numero_maps: str | None) -> None:
    """Exige número explícito e idêntico ao geocodificado; nunca presume precisão."""
    numero_informado = re.search(
        r"(?:^|[,;])\s*(?:n[uú]mero\s*|n[º°.]?\s*)?(\d{1,6})(?=\s*[,;]|\s*$)",
        endereco_texto,
        flags=re.IGNORECASE,
    )
    if numero_informado is None:
        raise ErroGoogleMaps("numero_entrega_nao_informado_em_campo_inequivoco")
    if str(numero_maps or "").strip() != numero_informado.group(1):
        raise ErroGoogleMaps("numero_entrega_nao_confirmado_pela_geocodificacao")


class CotadorEntregaAssistenteGoogleMaps:
    """Valida endereço e aplica a política do domínio Delivery sem criar novo canal."""

    def __init__(
        self,
        session: Session,
        *,
        secret_store: SecretStore,
    ) -> None:
        self._session = session
        self._secret_store = secret_store
        self._politica = RepositorioPoliticaEntregaSQLAlchemy(session)

    def cotar(
        self,
        *,
        contexto: ContextoExecucao,
        cliente_ref: str,
        endereco_texto: str,
        cep_informado: str,
    ) -> CotacaoEntregaAtendimento:
        if not cliente_ref.strip() or not endereco_texto.strip():
            raise ErroAssistenteAtendimento("endereco_entrega_incompleto")

        origem = self._politica.obter_origem(
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
        )
        areas = self._politica.listar_areas(
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
        )
        if origem is None:
            raise ErroDelivery("origem_entrega_nao_configurada")
        if not areas:
            raise ErroDelivery("areas_entrega_nao_configuradas")

        config_id = _configuracao_maps_id(
            self._session,
            contexto=contexto,
        )
        maps = FabricaAdaptersExternos(
            session=self._session,
            secret_store=self._secret_store,
        ).google_maps(
            contexto=contexto,
            configuracao_id=config_id,
        )

        origem_geo = maps.geocodificar(origem.endereco_texto)
        destino_geo = maps.geocodificar(endereco_texto)
        cep = cep_normalizado(cep_informado)
        if destino_geo.cep is None or cep_normalizado(destino_geo.cep) != cep:
            raise ErroGoogleMaps("cep nao confirmado pela geocodificacao")

        # Não converter correspondência aproximada em validação de domicílio.
        # CEP e rua corretos não provam que o Maps encontrou o número solicitado.
        _exigir_numero_entrega_confirmado(endereco_texto, destino_geo.numero)

        componentes = (
            destino_geo.logradouro,
            destino_geo.numero,
            destino_geo.bairro,
            destino_geo.cidade,
            destino_geo.uf,
        )
        if any(not str(valor or "").strip() for valor in componentes):
            raise ErroGoogleMaps("endereco geocodificado incompleto para entrega")

        endereco = EnderecoDelivery(
            endereco_id=str(
                uuid5(
                    NAMESPACE_URL,
                    f"{contexto.tenant_id}:{contexto.unidade_id}:"
                    f"{cliente_ref}:{destino_geo.place_id}",
                )
            ),
            cliente_ref=cliente_ref,
            cep=cep,
            logradouro=str(destino_geo.logradouro),
            numero=str(destino_geo.numero),
            bairro=str(destino_geo.bairro),
            cidade=str(destino_geo.cidade),
            uf=str(destino_geo.uf),
            validado=True,
        )
        area = _area_para_cep(
            areas,
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            cep=endereco.cep,
        )
        try:
            rota = maps.calcular_rota(
                origem=origem_geo.coordenada,
                destino=destino_geo.coordenada,
            )
        except ErroGoogleMaps as exc:
            raise ErroDelivery("rota_indisponivel_exige_gestor_entregador") from exc
        alcance = obter_alcance(self._session, tenant_id=contexto.tenant_id, unidade_id=contexto.unidade_id)
        if alcance is None:
            raise ErroDelivery("alcance_entrega_nao_configurado")
        alcance.validar_rota(rota.distancia_metros)

        return CotacaoEntregaAtendimento(
            endereco_formatado=destino_geo.endereco_formatado,
            cep=endereco.cep,
            place_id=destino_geo.place_id,
            latitude=destino_geo.coordenada.latitude,
            longitude=destino_geo.coordenada.longitude,
            distancia_metros=rota.distancia_metros,
            eta_rota_minutos=rota.eta_minutos,
            area_id=area.area_id,
            nome_area=area.nome,
            taxa=area.taxa,
            sla_minutos=area.sla_minutos,
            sla_maxutos=area.sla_maxutos,
            versao_area=area.versao,
        )
