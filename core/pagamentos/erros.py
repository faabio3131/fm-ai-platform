class ErroPagamento(Exception):
    """Erro de negocio financeiro, seguro para a borda."""


class RecursoPagamentoIndisponivel(ErroPagamento):
    pass


class OperacaoPagamentoNaoAutorizada(ErroPagamento):
    pass


class FonteFinanceiraNaoConfiavel(ErroPagamento):
    """Confirmação eletrônica sem evidência produzida por fonte financeira validada."""


class ConflitoIdempotenciaPagamento(ErroPagamento):
    pass


class ConcorrenciaPagamento(ErroPagamento):
    pass


class ValorPagamentoInvalido(ErroPagamento):
    pass


class EfeitoFinanceiroFiscalBloqueado(ErroPagamento):
    """Estado fiscal/procurement não autoriza efeito financeiro."""


class RegraTributariaAusente(ErroPagamento):
    """Não existe política explícita suficiente para reconhecer crédito."""


class LiquidacaoTardiaPagamento(ErroPagamento):
    """Liquidação de cobrança substituída/cancelada: nunca confirma.

    O dinheiro pode ter entrado no gateway depois da troca de forma;
    quem recebe este erro registra alerta auditável para conferência
    humana e estorno orientado, sem liberar pedido/cozinha de novo.
    """
