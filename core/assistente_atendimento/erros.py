"""Erros normalizados do Assistente de Atendimento V1."""


class ErroAssistenteAtendimento(RuntimeError):
    def __init__(self, codigo: str, detalhe: str | None = None) -> None:
        super().__init__(detalhe or codigo)
        self.codigo = codigo
        self.detalhe = detalhe


class ErroEnderecoConfirmadoDivergente(ErroAssistenteAtendimento):
    """Maps devolveu outro imóvel na cotação; exige novo aceite."""

    def __init__(self, sugestao) -> None:
        super().__init__("endereco_confirmado_place_id_divergente")
        self.sugestao = sugestao
