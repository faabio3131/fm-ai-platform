import pytest

from core.integracoes.google_maps import ErroGoogleMaps
from infra.assistente_atendimento.entrega_maps import (
    _exigir_numero_entrega_confirmado,
)


@pytest.mark.parametrize(
    "endereco",
    [
        "Rua das Palmeiras Fictícia, 123",
        "Rua das Palmeiras Fictícia, número 123",
        "Rua das Palmeiras Fictícia, nº 123, Jardim Exemplo",
    ],
)
def test_numero_geocodificado_coincide_com_informado(endereco):
    _exigir_numero_entrega_confirmado(endereco, "123")


@pytest.mark.parametrize(
    "endereco,numero_maps",
    [
        ("Rua das Palmeiras Fictícia, 123", "321"),
        ("Rua das Palmeiras Fictícia, 123", None),
        ("Rua das Palmeiras Fictícia, CEP 99999-000", "123"),
        ("Rua das Palmeiras Fictícia", "123"),
    ],
)
def test_nao_homologa_cotacao_com_numero_ausente_ou_divergente(endereco, numero_maps):
    with pytest.raises(ErroGoogleMaps):
        _exigir_numero_entrega_confirmado(endereco, numero_maps)
