"""Cotação comercial de entrega do Assistente usando Delivery + Google Maps existentes."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.orm import Session

from core.assistente_atendimento.atendimento_modelos import (
    CotacaoEntregaAtendimento,
    EnderecoSugeridoAtendimento,
)
from core.assistente_atendimento.erros import (
    ErroAssistenteAtendimento,
    ErroEnderecoConfirmadoDivergente,
)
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
from infra.integracoes.consulta_postal import logradouro_por_cep
from infra.integracoes.fabrica_adapters import FabricaAdaptersExternos
from infra.integracoes.repositorio_sqlalchemy import (
    RepositorioConfiguracoesExternasSQLAlchemy,
)

logger = logging.getLogger(__name__)

# Motivos estáveis do provedor que podem ir ao log. Qualquer outra
# mensagem vira só o nome da classe: texto livre do provedor pode
# carregar endereço/CEP e nunca entra no log.
_MOTIVOS_PROVEDOR = (
    "BILLING_NOT_ENABLED",
    "API_KEY_INVALID",
    "API_NOT_AUTHORIZED",
    "APPLICATION_RESTRICTION",
    "REQUEST_DENIED",
    "OVER_QUERY_LIMIT",
    "INVALID_REQUEST",
    "google_maps_nao_homologado_no_escopo",
    "google_maps_configuracao_ambigua",
)


def _motivo_provedor(exc: BaseException) -> str:
    mensagem = str(exc)
    for motivo in _MOTIVOS_PROVEDOR:
        if motivo in mensagem:
            return motivo
    http = re.search(r"HTTP (\d{3})", mensagem)
    if http:
        return f"HTTP_{http.group(1)}"
    return type(exc).__name__


def _resumo_candidato(candidato, *, cep: str, numero: str) -> dict:
    """Resumo sem PII: só precisão, tipos e presença de componentes."""
    componentes = {
        "logradouro": candidato.logradouro,
        "numero": candidato.numero,
        "bairro": candidato.bairro,
        "cidade": candidato.cidade,
        "uf": candidato.uf,
        "cep": candidato.cep,
        "place_id": candidato.place_id,
        "endereco_formatado": candidato.endereco_formatado,
    }
    return {
        "location_type": getattr(candidato, "tipo_localizacao", None),
        "partial_match": bool(getattr(candidato, "parcial", False)),
        "types": [str(tipo) for tipo in getattr(candidato, "tipos", ()) or ()],
        "componentes": {
            nome: bool(str(valor or "").strip())
            for nome, valor in componentes.items()
        },
        "cep_confere": bool(
            candidato.cep and cep_normalizado(candidato.cep) == cep
        ),
        "numero_confere": (
            _numero_normalizado(candidato.numero) == _numero_normalizado(numero)
        ),
    }


def _log_consulta_endereco(
    *,
    codigo: str,
    variante: str,
    fallback_postal: str,
    candidatos=(),
    cep: str = "",
    numero: str = "",
    motivo_provedor: str | None = None,
) -> None:
    """Log estruturado da consulta, sem CEP, número, rua ou place_id."""
    registro = {
        "codigo": codigo,
        "variante": variante,
        "fallback_postal": fallback_postal,
        "quantidade_candidatos": len(candidatos),
        "candidatos": [
            _resumo_candidato(candidato, cep=cep, numero=numero)
            for candidato in candidatos
        ],
    }
    if motivo_provedor:
        registro["motivo_provedor"] = motivo_provedor
    logger.info(
        "consulta_endereco_maps %s",
        json.dumps(registro, ensure_ascii=False, sort_keys=True),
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
            if config.servico == "mapas" and config.provedor == "google_maps"
        ]

    plataforma = _maps(FM_PLATFORM_TENANT_ID, FM_PLATFORM_UNIT_ID)
    if plataforma:
        candidatas = [
            config for config in plataforma if config.habilitada and config.homologada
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


def _exigir_numero_entrega_confirmado(
    endereco_texto: str, numero_maps: str | None
) -> None:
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


def _numero_normalizado(numero: object) -> str:
    texto = re.sub(r"[^0-9A-Za-z]", "", str(numero or "")).upper()
    if texto.isdigit():
        return texto.lstrip("0") or "0"
    return texto


def _candidato_compativel(candidato, *, cep: str, numero: str) -> bool:
    """Único padrão aceito para sugerir/cotar: exato, completo e ROOFTOP."""
    componentes = (
        candidato.logradouro,
        candidato.numero,
        candidato.bairro,
        candidato.cidade,
        candidato.uf,
        candidato.endereco_formatado,
        candidato.place_id,
    )
    if any(not str(valor or "").strip() for valor in componentes):
        return False
    if not candidato.cep or cep_normalizado(candidato.cep) != cep:
        return False
    if _numero_normalizado(candidato.numero) != _numero_normalizado(numero):
        return False
    if getattr(candidato, "parcial", False):
        return False
    return getattr(candidato, "tipo_localizacao", None) == "ROOFTOP"


def _compativeis_unicos(candidatos, *, cep: str, numero: str) -> list:
    unicos: dict[tuple[str, ...], object] = {}
    for candidato in candidatos:
        if not _candidato_compativel(candidato, cep=cep, numero=numero):
            continue
        chave = (
            str(candidato.place_id),
            str(candidato.logradouro).casefold(),
            _numero_normalizado(candidato.numero),
            str(candidato.bairro).casefold(),
            str(candidato.cidade).casefold(),
            str(candidato.uf).upper(),
            cep,
        )
        unicos.setdefault(chave, candidato)
    return list(unicos.values())


def _classificar_sem_compativel(candidatos, *, cep: str, numero: str) -> str:
    if candidatos and all(
        candidato.cep and cep_normalizado(candidato.cep) != cep
        for candidato in candidatos
    ):
        return "endereco_maps_cep_divergente"
    for candidato in candidatos:
        if (
            candidato.cep
            and cep_normalizado(candidato.cep) == cep
            and candidato.numero
            and _numero_normalizado(candidato.numero) != _numero_normalizado(numero)
        ):
            return "endereco_maps_numero_divergente"
    for candidato in candidatos:
        if (
            candidato.cep
            and cep_normalizado(candidato.cep) == cep
            and _numero_normalizado(candidato.numero) == _numero_normalizado(numero)
            and (
                getattr(candidato, "parcial", False)
                or getattr(candidato, "tipo_localizacao", None) != "ROOFTOP"
            )
        ):
            return "endereco_maps_parcial"
    return "endereco_maps_incompleto"


def _adapter_maps(session: Session, *, secret_store: SecretStore, contexto):
    config_id = _configuracao_maps_id(session, contexto=contexto)
    return FabricaAdaptersExternos(
        session=session,
        secret_store=secret_store,
    ).google_maps(
        contexto=contexto,
        configuracao_id=config_id,
    )


class ConsultorEnderecoEntregaGoogleMaps:
    """Consulta CEP+número sem cotar, salvar ou validar endereço.

    Retorna apenas sugestão única, exata e ROOFTOP para confirmação do
    cliente. Resultado parcial/aproximado/ambíguo/divergente ou Maps
    indisponível falha fechado com código estável. A consulta postal,
    quando usada, envia somente o CEP e a rua retornada serve apenas
    para formular nova consulta ao Maps.
    """

    def __init__(
        self,
        session: Session,
        *,
        secret_store: SecretStore,
        consulta_postal: Callable[[str], dict[str, str] | None] | None = None,
    ) -> None:
        self._session = session
        self._secret_store = secret_store
        self._consulta_postal = consulta_postal or logradouro_por_cep

    def consultar(
        self,
        *,
        contexto: ContextoExecucao,
        cep: str,
        numero: str,
        endereco_texto: str | None = None,
    ) -> EnderecoSugeridoAtendimento:
        cep_limpo = cep_normalizado(cep)
        numero_limpo = " ".join(str(numero).split()).strip()
        variante = "endereco_texto" if endereco_texto else "cep_numero"
        fallback_postal = "nao_aplicavel" if endereco_texto else "nao_usado"
        if len(cep_limpo) != 8 or not numero_limpo:
            _log_consulta_endereco(
                codigo="endereco_entrega_incompleto",
                variante=variante,
                fallback_postal=fallback_postal,
            )
            raise ErroAssistenteAtendimento("endereco_entrega_incompleto")
        cep_formatado = f"{cep_limpo[:5]}-{cep_limpo[5:]}"
        try:
            maps = _adapter_maps(
                self._session,
                secret_store=self._secret_store,
                contexto=contexto,
            )
        except Exception as exc:
            _log_consulta_endereco(
                codigo="endereco_maps_indisponivel",
                variante=variante,
                fallback_postal=fallback_postal,
                motivo_provedor=_motivo_provedor(exc),
            )
            raise ErroAssistenteAtendimento("endereco_maps_indisponivel") from exc

        consultas: list[str] = []
        if endereco_texto and endereco_texto.strip():
            texto = " ".join(endereco_texto.split())
            # Só a rua (fallback "qual é a rua?") não pode omitir o
            # número já coletado: sem ele a consulta volta parcial e
            # custa uma rodada extra pedindo o bairro.
            if not re.search(
                r"(?:n[uú]mero|n[º°.])\s*"
                + re.escape(numero_limpo)
                + r"(?!\d)",
                texto,
                flags=re.IGNORECASE,
            ):
                texto = f"{texto}, número {numero_limpo}"
            if cep_limpo not in re.sub(r"\D", "", texto):
                texto = f"{texto}, CEP {cep_formatado}"
            consultas.append(texto)
        else:
            consultas.append(f"{cep_formatado}, número {numero_limpo}, Brasil")

        todos_candidatos: list = []
        for indice, consulta in enumerate(consultas):
            variante_atual = variante if indice == 0 else "fallback_postal"
            try:
                candidatos = maps.geocodificar_candidatos(consulta)
            except Exception as exc:
                _log_consulta_endereco(
                    codigo="endereco_maps_indisponivel",
                    variante=variante_atual,
                    fallback_postal=fallback_postal,
                    candidatos=todos_candidatos,
                    cep=cep_limpo,
                    numero=numero_limpo,
                    motivo_provedor=_motivo_provedor(exc),
                )
                raise ErroAssistenteAtendimento("endereco_maps_indisponivel") from exc
            todos_candidatos.extend(candidatos)
            compativeis = _compativeis_unicos(
                candidatos, cep=cep_limpo, numero=numero_limpo
            )
            if len(compativeis) > 1:
                _log_consulta_endereco(
                    codigo="endereco_maps_ambiguo",
                    variante=variante_atual,
                    fallback_postal=fallback_postal,
                    candidatos=todos_candidatos,
                    cep=cep_limpo,
                    numero=numero_limpo,
                )
                raise ErroAssistenteAtendimento("endereco_maps_ambiguo")
            if len(compativeis) == 1:
                candidato = compativeis[0]
                _log_consulta_endereco(
                    codigo="sugestao_unica",
                    variante=variante_atual,
                    fallback_postal=fallback_postal,
                    candidatos=todos_candidatos,
                    cep=cep_limpo,
                    numero=numero_limpo,
                )
                return EnderecoSugeridoAtendimento(
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    cep=cep_limpo,
                    numero=numero_limpo,
                    logradouro=str(candidato.logradouro),
                    bairro=str(candidato.bairro),
                    cidade=str(candidato.cidade),
                    uf=str(candidato.uf),
                    endereco_formatado=str(candidato.endereco_formatado),
                    place_id=str(candidato.place_id),
                )
            if indice == 0 and not endereco_texto:
                # Ajuda postal: somente CEP sai daqui. A rua retornada
                # não prova imóvel/número; ela só monta a 2ª consulta
                # ao Maps, que continua exigindo exato + ROOFTOP.
                try:
                    postal = self._consulta_postal(cep_limpo)
                except Exception:  # noqa: BLE001 - ajuda postal é opcional
                    postal = None
                    fallback_postal = "erro"
                if postal and postal.get("logradouro"):
                    fallback_postal = "ok_logradouro"
                    consultas.append(
                        f"{postal['logradouro']}, {numero_limpo}, "
                        f"{postal.get('bairro') or ''}, "
                        f"{postal.get('localidade') or ''}/"
                        f"{postal.get('uf') or ''}, CEP {cep_formatado}, Brasil"
                    )
                elif fallback_postal != "erro":
                    # ViaCEP sem logradouro (CEP de localidade),
                    # timeout e erro chegam aqui como None.
                    fallback_postal = "sem_logradouro_ou_indisponivel"

        codigo = _classificar_sem_compativel(
            todos_candidatos, cep=cep_limpo, numero=numero_limpo
        )
        _log_consulta_endereco(
            codigo=codigo,
            variante="fallback_postal" if len(consultas) > 1 else variante,
            fallback_postal=fallback_postal,
            candidatos=todos_candidatos,
            cep=cep_limpo,
            numero=numero_limpo,
        )
        raise ErroAssistenteAtendimento(codigo)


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
        place_id_confirmado: str | None = None,
        numero_confirmado: str | None = None,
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

        maps = _adapter_maps(
            self._session,
            secret_store=self._secret_store,
            contexto=contexto,
        )

        origem_geo = maps.geocodificar(origem.endereco_texto)
        cep = cep_normalizado(cep_informado)
        # Número confirmado é dado estruturado da proposta aceita
        # (junto do place_id): nunca reler da string formatada do
        # Maps, cujo formato BR ("Rua X, 123 - Bairro, ...") não
        # casa no parser de texto e derrubava a confirmação.
        numero = " ".join(str(numero_confirmado or "").split()).strip()
        if not numero:
            numero_match = re.search(
                r"(?:^|[,;])\s*(?:n[uú]mero\s*|n[º°.]?\s*)?(\d{1,6}[A-Za-z]?)"
                r"(?=\s*[,;]|\s*$)",
                endereco_texto,
                flags=re.IGNORECASE,
            )
            if numero_match is None:
                raise ErroGoogleMaps(
                    "numero_entrega_nao_informado_em_campo_inequivoco"
                )
            numero = numero_match.group(1)
        candidatos = maps.geocodificar_candidatos(endereco_texto)
        compativeis = _compativeis_unicos(
            candidatos, cep=cep, numero=numero
        )
        if len(compativeis) > 1:
            raise ErroGoogleMaps("endereco_maps_ambiguo")
        if len(compativeis) != 1:
            # Não converter correspondência parcial/aproximada, CEP ou
            # número divergente em validação de domicílio.
            raise ErroGoogleMaps(
                _classificar_sem_compativel(
                    candidatos, cep=cep, numero=numero
                )
            )
        destino_geo = compativeis[0]
        if (
            place_id_confirmado
            and str(destino_geo.place_id) != place_id_confirmado.strip()
        ):
            # Segunda consulta devolveu outro imóvel com mesmo CEP e
            # número: nunca cotar B com o aceite dado ao imóvel A.
            raise ErroEnderecoConfirmadoDivergente(
                EnderecoSugeridoAtendimento(
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    cep=cep,
                    numero=numero,
                    logradouro=str(destino_geo.logradouro),
                    bairro=str(destino_geo.bairro),
                    cidade=str(destino_geo.cidade),
                    uf=str(destino_geo.uf),
                    endereco_formatado=str(destino_geo.endereco_formatado),
                    place_id=str(destino_geo.place_id),
                )
            )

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
        alcance = obter_alcance(
            self._session, tenant_id=contexto.tenant_id, unidade_id=contexto.unidade_id
        )
        if alcance is None:
            raise ErroDelivery("alcance_entrega_nao_configurado")
        alcance.validar_rota(rota.distancia_metros)

        return CotacaoEntregaAtendimento(
            endereco_formatado=destino_geo.endereco_formatado,
            cep=endereco.cep,
            place_id=destino_geo.place_id,
            numero=str(destino_geo.numero),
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
