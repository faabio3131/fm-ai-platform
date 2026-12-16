"""Composition root comercial do Agente Inteligente de Atendimento V1."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from application.ai_router_runtime import construir_ai_model_router
from application.assistente_handoff_transacoes import HandoffAssistenteTransacionalV1
from core.ai_router import CapabilityIA, ConteudoAudioIA, SolicitacaoIA
from core.assistente_atendimento.atendimento_modelos import (
    EnderecoSugeridoAtendimento,
    EstadoAtendimento,
    ModalidadePedidoAtendimento,
    MomentoPagamentoAtendimento,
    OpcoesPagamentoAtendimento,
    PagadorAtendimento,
    PreferenciaPagamentoAtendimento,
    ProdutoCatalogoAtendimento,
    ResultadoAtendimento,
    ResultadoCheckoutAssistente,
)
from core.assistente_atendimento.atendimento_servicos import (
    ServicoAssistenteAtendimento,
)
from core.assistente_atendimento.checkout_adapter import CheckoutAssistenteV1
from core.assistente_atendimento.contexto import ContextoAtendimento
from core.assistente_atendimento.customer_context import ContextoClienteAutorizado
from core.assistente_atendimento.entradas import (
    EntradaAtendimento,
    ModalidadeEntrada,
)
from core.assistente_atendimento.erros import ErroAssistenteAtendimento
from core.delivery.erros import ErroDelivery
from core.gerente_ia.erros import ErroGerenteIA
from core.pagamentos.modelos import MetodoPagamento
from core.seguranca.auditoria import EventoAuditoria
from core.seguranca.contexto import ContextoExecucao
from core.seguranca.permissoes import MATRIZ_PADRAO, Papel, Permissao
from infra.assistente_atendimento.clientes_sqlalchemy import (
    ClientesAtendimentoSQLAlchemy,
)
from infra.assistente_atendimento.contexto_cliente_sqlalchemy import (
    ContextoClienteAtendimentoSQLAlchemy,
)
from infra.assistente_atendimento.entrega_maps import (
    ConsultorEnderecoEntregaGoogleMaps,
    CotadorEntregaAssistenteGoogleMaps,
)
from infra.crm.enderecos_sqlalchemy import EncryptedSQLAlchemyAddressStore
from infra.gerente_ia.modelos_orm import DisponibilidadeProdutoORM
from infra.legacy_product_scope import listar_produtos_legados
from infra.seguranca.auditoria_sqlalchemy import RepositorioAuditoriaSQLAlchemy
from infra.seguranca.segredos_sqlalchemy import EncryptedSQLAlchemySecretStore
from infra.transacoes.uow import UnitOfWorkV1

SessionFactory = Callable[[], Session]


def _contexto_agente(contexto_solicitante: ContextoExecucao) -> ContextoExecucao:
    """Cria principal técnico estreito preservando escopo e causalidade humana."""

    permissoes = set(MATRIZ_PADRAO[Papel.ATENDIMENTO])
    permissoes.add(Permissao.CLIENTE_EDITAR)

    return ContextoExecucao(
        tenant_id=contexto_solicitante.tenant_id,
        unidade_id=contexto_solicitante.unidade_id,
        usuario_id="assistente-atendimento-v1",
        papeis=frozenset({Papel.ATENDIMENTO}),
        permissoes=frozenset(permissoes),
        correlation_id=contexto_solicitante.correlation_id,
        solicitado_em=contexto_solicitante.solicitado_em,
        origem="assistente_atendimento_v1",
        causation_id=(
            contexto_solicitante.causation_id or contexto_solicitante.correlation_id
        ),
        request_id=contexto_solicitante.request_id,
        metadata=(("solicitante_usuario_id", contexto_solicitante.usuario_id),),
        unidades_permitidas=frozenset({contexto_solicitante.unidade_id}),
        identidade_sistema=True,
        motivo_sistema="atendimento digital governado solicitado no runtime comercial",
    )


def _valor(row, nome: str):
    if hasattr(row, nome):
        return getattr(row, nome)
    mapping = getattr(row, "_mapping", None)
    if mapping is not None and nome in mapping:
        return mapping[nome]
    raise KeyError(nome)


def _catalogo(
    session: Session,
    *,
    contexto: ContextoExecucao,
) -> tuple[ProdutoCatalogoAtendimento, ...]:
    rows = listar_produtos_legados(
        session,
        tenant_id=contexto.tenant_id,
        unidade_id=contexto.unidade_id,
    )

    pausados = {
        str(produto_id)
        for produto_id in session.scalars(
            select(DisponibilidadeProdutoORM.produto_id).where(
                DisponibilidadeProdutoORM.tenant_id == contexto.tenant_id,
                DisponibilidadeProdutoORM.unidade_id == contexto.unidade_id,
                DisponibilidadeProdutoORM.pausado.is_(True),
            )
        ).all()
    }

    produtos: list[ProdutoCatalogoAtendimento] = []
    for row in rows:
        produto_id = str(_valor(row, "id"))
        if produto_id in pausados:
            continue

        nome = str(_valor(row, "nome") or "").strip()
        preco = Decimal(str(_valor(row, "preco_venda") or "0"))
        if not nome or preco < 0:
            continue

        produtos.append(
            ProdutoCatalogoAtendimento(
                produto_id=produto_id,
                tenant_id=contexto.tenant_id,
                unidade_id=contexto.unidade_id,
                nome=nome,
                preco=preco,
                ativo=True,
            )
        )

    return tuple(produtos)


def _prompt_interpretacao(
    *,
    nome_publico: str,
    mensagem: str,
    catalogo: tuple[ProdutoCatalogoAtendimento, ...],
    contexto_conversa: str | None = None,
) -> str:
    menu = "\n".join(
        f"- {produto.nome} | R$ {produto.preco:.2f}" for produto in catalogo
    )
    contexto_txt = (
        "CONTEXTO DA CONVERSA (já coletado; não repergunte nem "
        f"descarte):\n{contexto_conversa.strip()}\n"
        if contexto_conversa and contexto_conversa.strip()
        else ""
    )
    return (
        f"Você é {nome_publico}, agente digital de atendimento do estabelecimento.\n"
        "Sua tarefa nesta etapa é SOMENTE interpretar a intenção do cliente. "
        "Não confirme pagamento, não crie pedido e não invente produto, preço, "
        "desconto, disponibilidade, endereço ou status.\n"
        "Use exclusivamente nomes EXATOS do catálogo abaixo. Variações naturais "
        "do mesmo item (ex.: 'pizza de mussarela' para 'Pizza Mussarela') devem "
        "virar o nome exato quando houver um único candidato claro. Se o pedido "
        "for genérico/ambíguo (ex.: só 'pizza') ou não estiver no catálogo, "
        "mantenha o termo pedido pelo cliente; o serviço determinístico lista "
        "as opções reais e pede esclarecimento, sem fechar pedido presumido.\n"
        "Se a mensagem for só saudação ou não pedir item nenhum, retorne "
        '"itens":[] e uma resposta acolhedora; o serviço apresenta o cardápio.\n'
        "Para modalidade, use somente retirada, entrega ou indefinida. "
        "Só copie endereco_texto quando o próprio cliente informou endereço. "
        "Se o cliente informou forma de pagamento, preencha pagamento com "
        "pix, cartao_credito, cartao_debito, dinheiro ou "
        "pagamento_na_entrega; troco_para só para dinheiro, quando ele "
        "disser para quanto precisa de troco. Nunca invente dado que o "
        "cliente não disse; campo não informado fica null.\n"
        f"{contexto_txt}"
        "Retorne SOMENTE JSON puro, sem markdown, com exatamente este schema:\n"
        '{"cliente_nome":"nome informado ou Cliente",'
        '"itens":[{"nome_produto":"nome EXATO","quantidade":1}],'
        '"resposta_cliente":"resumo para conferência, sem afirmar pagamento",'
        '"modalidade":"retirada|entrega|indefinida",'
        '"endereco_texto":null,"pagamento":null,"troco_para":null}\n'
        f"CATÁLOGO AUTORIZADO:\n{menu}\n"
        f"MENSAGEM DO CLIENTE:\n{mensagem.strip()}"
    )


_FRASES_HISTORICO = (
    "o de sempre",
    "meu pedido de sempre",
    "pedido de sempre",
    "o mesmo de sempre",
    "repete meu ultimo pedido",
    "repete meu último pedido",
    "meu ultimo pedido",
    "meu último pedido",
)


def _texto_pede_historico(texto: str) -> bool:
    normalizado = " ".join(texto.casefold().strip().split())
    return any(frase in normalizado for frase in _FRASES_HISTORICO)


def _raw_historico_autorizado(
    *,
    mensagem: str,
    contexto_cliente: ContextoClienteAutorizado | None,
    catalogo: tuple[ProdutoCatalogoAtendimento, ...],
) -> str | None:
    if not _texto_pede_historico(mensagem):
        return None
    if contexto_cliente is None or not contexto_cliente.historico:
        return None

    ultimo = contexto_cliente.historico[0]
    atuais = {produto.produto_id: produto for produto in catalogo if produto.ativo}
    itens: list[dict[str, object]] = []
    for item_historico in ultimo.itens:
        atual = atuais.get(item_historico.produto_id)
        if atual is None:
            return json.dumps(
                {
                    "cliente_nome": "Cliente",
                    "itens": [
                        {
                            "nome_produto": item_historico.nome_produto,
                            "quantidade": item_historico.quantidade,
                        }
                    ],
                    "resposta_cliente": (
                        "O pedido anterior precisa ser revisto porque um item "
                        "não está disponível no catálogo atual."
                    ),
                    "modalidade": "indefinida",
                    "endereco_texto": None,
                },
                ensure_ascii=False,
            )
        itens.append(
            {
                "nome_produto": atual.nome,
                "quantidade": item_historico.quantidade,
            }
        )

    return json.dumps(
        {
            "cliente_nome": "Cliente",
            "itens": itens,
            "resposta_cliente": (
                "Recuperei o último pedido real. Vou revalidar preços, "
                "disponibilidade, modalidade, endereço e pagamento antes de confirmar."
            ),
            "modalidade": "indefinida",
            "endereco_texto": None,
        },
        ensure_ascii=False,
    )


def _auditar_customer_context(
    *,
    session: Session,
    contexto: ContextoExecucao,
    customer_context: ContextoClienteAutorizado,
) -> None:
    metadata: dict[str, str | int | bool] = {
        "finalidade": customer_context.finalidade,
        "historico_count": len(customer_context.historico),
        "consentimentos_count": len(customer_context.consentimentos),
        "possui_endereco_salvo": customer_context.possui_endereco_salvo,
    }
    if customer_context.historico:
        metadata["ultimo_pedido_id"] = customer_context.historico[0].pedido_id
    RepositorioAuditoriaSQLAlchemy(session).adicionar(
        EventoAuditoria(
            audit_id=f"audit-{uuid4().hex}",
            tenant_id=contexto.tenant_id,
            unidade_id=contexto.unidade_id,
            usuario_id=contexto.usuario_id,
            papel_efetivo=(
                min(contexto.papeis, key=lambda item: item.value)
                if contexto.papeis
                else None
            ),
            acao="assistente_atendimento.customer_context",
            recurso_tipo="ClienteCRM",
            recurso_id=customer_context.cliente_ref,
            resultado="resolvido",
            motivo="contexto minimizado autorizado para finalidade atendimento",
            correlation_id=contexto.correlation_id,
            timestamp=datetime.now(timezone.utc),
            origem="assistente_atendimento_v1",
            politica="customer_context_minimization_v1",
            causation_id=contexto.causation_id,
            metadata=tuple(sorted(metadata.items())),
        )
    )


def _cep_no_texto(texto: str | None) -> str | None:
    if not texto:
        return None
    candidatos = re.findall(r"(?<!\d)(\d{5})[-\s]?(\d{3})(?!\d)", texto)
    if len(candidatos) != 1:
        return None
    return "".join(candidatos[0])


@dataclass(frozen=True)
class ResultadoRuntimeAssistente:
    contexto: ContextoAtendimento
    resultado: ResultadoAtendimento


class RuntimeAssistenteAtendimentoV1:
    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory
        self._handoff = HandoffAssistenteTransacionalV1(session_factory)
        self._checkout = CheckoutAssistenteV1(session_factory=session_factory)

    def _opcoes_pagamento(
        self, contexto: ContextoExecucao
    ) -> OpcoesPagamentoAtendimento:
        # D4 fail-closed: sem gateway homologado em produção, a conversa
        # só oferece pagamento na entrega/retirada.
        try:
            from application.cobranca_online import resolver_opcoes_cobranca

            db = self._session_factory()
            try:
                return resolver_opcoes_cobranca(
                    session=db,
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                )
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            return OpcoesPagamentoAtendimento.somente_na_entrega()

    def _servico(
        self, contexto: ContextoExecucao | None = None
    ) -> ServicoAssistenteAtendimento:
        opcoes = (
            self._opcoes_pagamento(contexto)
            if contexto is not None
            else OpcoesPagamentoAtendimento.somente_na_entrega()
        )
        return ServicoAssistenteAtendimento(
            checkout=self._checkout,
            handoff=self._handoff,
            opcoes_pagamento=opcoes,
        )

    def _servico_do_runtime(
        self, runtime: ResultadoRuntimeAssistente
    ) -> ServicoAssistenteAtendimento:
        return self._servico(runtime.contexto.contexto_execucao)

    def _tentar_cotacao_do_texto(
        self,
        runtime: ResultadoRuntimeAssistente,
    ) -> ResultadoRuntimeAssistente:
        carrinho = runtime.resultado.carrinho
        if (
            carrinho is None
            or carrinho.modalidade is not ModalidadePedidoAtendimento.ENTREGA
            or runtime.resultado.estado
            is not EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
            or not carrinho.endereco_solicitado
            or not carrinho.endereco_confirmado
        ):
            return runtime
        cep = _cep_no_texto(carrinho.endereco_solicitado)
        if cep is None:
            return runtime
        try:
            return self.cotar_entrega(
                runtime_anterior=runtime,
                endereco_texto=carrinho.endereco_solicitado,
                cep=cep,
            )
        except (
            ErroDelivery,
            ErroAssistenteAtendimento,
            LookupError,
            ValueError,
        ) as exc:
            # Nunca silêncio: cotação do texto que falha na validação
            # (ex.: endereço dito junto com a modalidade, ou recotação
            # após cadastro) pede o endereço completo de novo e limpa
            # o inválido, em vez de derrubar o webhook com exceção.
            codigo = getattr(exc, "codigo", None) or str(exc)
            if codigo == "cliente_novo_exige_cadastro_antes_da_cotacao":
                return ResultadoRuntimeAssistente(
                    contexto=runtime.contexto,
                    resultado=replace(
                        runtime.resultado,
                        estado=EstadoAtendimento.AGUARDANDO_DADOS_CLIENTE,
                        mensagem=(
                            "Anotei o endereço. Para concluir, posso "
                            "registrar seu contato nesta loja? Responda "
                            "sim para continuar ou peça um atendente."
                        ),
                        auditoria=(
                            *runtime.resultado.auditoria,
                            ("cotacao_entrega", codigo),
                        ),
                    ),
                )
            if codigo in {
                "fora_da_area_de_entrega",
                "fora_do_alcance_entrega",
            }:
                mensagem = (
                    "Esse endereço fica fora da nossa área de entrega. "
                    "Você prefere:\n1. Retirada na loja\n"
                    "2. Informar outro endereço\n"
                    "Responda com o número ou o nome da opção."
                )
                estado = EstadoAtendimento.AGUARDANDO_MODALIDADE_ENTREGA
                carrinho_limpo = replace(
                    carrinho,
                    modalidade=ModalidadePedidoAtendimento.INDEFINIDA,
                    endereco_solicitado=None,
                    entrega=None,
                    endereco_cep_solicitado=None,
                    endereco_numero_solicitado=None,
                    endereco_sugerido=None,
                    endereco_confirmado=False,
                )
            else:
                mensagem = (
                    "Não consegui validar esse endereço agora. "
                    "Me passa o CEP e o número do imóvel que eu tento "
                    "de novo. "
                    "Se preferir, responda retirada."
                )
                estado = EstadoAtendimento.AGUARDANDO_ENDERECO_ENTREGA
                carrinho_limpo = replace(
                    carrinho,
                    endereco_solicitado=None,
                    entrega=None,
                    endereco_sugerido=None,
                    endereco_confirmado=False,
                )
            return ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=replace(
                    runtime.resultado,
                    estado=estado,
                    mensagem=mensagem,
                    carrinho=carrinho_limpo,
                    auditoria=(
                        *runtime.resultado.auditoria,
                        ("cotacao_entrega", codigo or "erro"),
                    ),
                ),
            )

    def _interpretar_entrada(
        self,
        *,
        contexto: ContextoExecucao,
        conversa_id: str,
        mensagem_id: str,
        identificador_cliente: str,
        texto_interpretacao: str,
        nome_publico: str,
        entrada: EntradaAtendimento,
        contexto_conversa: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            clientes = ClientesAtendimentoSQLAlchemy(db)
            cliente = clientes.identificar_por_canal(
                contexto=contexto,
                canal="whatsapp",
                identificador_externo=identificador_cliente,
            )
            catalogo = _catalogo(db, contexto=contexto)
            if not catalogo:
                raise ErroGerenteIA("catalogo_indisponivel")

            customer_context = None
            if cliente.cliente_ref is not None:
                customer_context = ContextoClienteAtendimentoSQLAlchemy(db).resolver(
                    contexto=contexto,
                    cliente_ref=cliente.cliente_ref,
                )
                _auditar_customer_context(
                    session=db,
                    contexto=contexto,
                    customer_context=customer_context,
                )
                uow.commit()

            raw = _raw_historico_autorizado(
                mensagem=texto_interpretacao,
                contexto_cliente=customer_context,
                catalogo=catalogo,
            )
            sem_historico = raw is None and _texto_pede_historico(texto_interpretacao)
            if sem_historico:
                raw = json.dumps(
                    {
                        "cliente_nome": "Cliente",
                        "itens": [],
                        "resposta_cliente": "sem histórico",
                        "modalidade": "indefinida",
                        "endereco_texto": None,
                        "pagamento": None,
                        "troco_para": None,
                    },
                    ensure_ascii=False,
                )
            if raw is None:
                secret_store = EncryptedSQLAlchemySecretStore(db)
                router = construir_ai_model_router(
                    session=db,
                    contexto=contexto,
                    secret_store=secret_store,
                )
                roteado = router.executar(
                    SolicitacaoIA(
                        tenant_id=contexto.tenant_id,
                        unidade_id=contexto.unidade_id,
                        request_id=mensagem_id,
                        correlation_id=contexto.correlation_id,
                        capability=CapabilityIA.ATENDIMENTO_INTERPRETACAO,
                        conteudo=_prompt_interpretacao(
                            nome_publico=nome_publico,
                            mensagem=texto_interpretacao,
                            catalogo=catalogo,
                            contexto_conversa=contexto_conversa,
                        ),
                    )
                )
                raw = str(roteado.conteudo)
        finally:
            db.close()

        contexto_atendimento = ContextoAtendimento(
            contexto_execucao=contexto,
            conversa_id=conversa_id,
            canal="whatsapp",
            cliente=cliente,
            customer_context=customer_context,
        )
        runtime = ResultadoRuntimeAssistente(
            contexto=contexto_atendimento,
            resultado=self._servico(contexto).interpretar(
                contexto=contexto_atendimento,
                entrada=entrada,
                raw_ia=raw,
                catalogo=catalogo,
            ),
        )
        if sem_historico:
            from dataclasses import replace as _replace

            runtime = ResultadoRuntimeAssistente(
                contexto=runtime.contexto,
                resultado=_replace(
                    runtime.resultado,
                    mensagem=(
                        "Não achei um pedido anterior seu aqui nesta loja. "
                        + runtime.resultado.mensagem
                    ),
                ),
            )
        if cliente.cliente_ref is not None:
            return self._tentar_cotacao_do_texto(runtime)
        return runtime

    def interpretar_texto(
        self,
        *,
        contexto_solicitante: ContextoExecucao,
        conversa_id: str,
        mensagem_id: str,
        identificador_cliente: str,
        mensagem: str,
        nome_publico: str,
        contexto_conversa: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        if not identificador_cliente.strip() or not mensagem.strip():
            raise ValueError("cliente e mensagem são obrigatórios")

        contexto = _contexto_agente(contexto_solicitante)
        entrada = EntradaAtendimento(
            mensagem_id=mensagem_id,
            modalidade=ModalidadeEntrada.TEXTO,
            texto_original=mensagem,
        )
        return self._interpretar_entrada(
            contexto=contexto,
            conversa_id=conversa_id,
            mensagem_id=mensagem_id,
            identificador_cliente=identificador_cliente,
            texto_interpretacao=entrada.texto_para_interpretacao,
            nome_publico=nome_publico,
            entrada=entrada,
            contexto_conversa=contexto_conversa,
        )

    def transcrever_audio(
        self,
        *,
        contexto_solicitante: ContextoExecucao,
        mensagem_id: str,
        audio: bytes,
        mime_type: str,
    ) -> str:
        contexto = _contexto_agente(contexto_solicitante)
        db = self._session_factory()
        try:
            secret_store = EncryptedSQLAlchemySecretStore(db)
            router = construir_ai_model_router(
                session=db,
                contexto=contexto,
                secret_store=secret_store,
            )
            transcricao = router.executar(
                SolicitacaoIA(
                    tenant_id=contexto.tenant_id,
                    unidade_id=contexto.unidade_id,
                    request_id=f"{mensagem_id}:transcricao",
                    correlation_id=contexto.correlation_id,
                    capability=CapabilityIA.ATENDIMENTO_TRANSCRICAO,
                    conteudo=ConteudoAudioIA(
                        audio=audio,
                        mime_type=mime_type,
                        instrucao=(
                            "Transcreva fielmente este áudio de atendimento em "
                            "português. Retorne somente a transcrição, sem resumo, "
                            "sem interpretação e sem adicionar informações."
                        ),
                    ),
                )
            )
            texto = str(transcricao.conteudo).strip()
            if not texto:
                raise ErroGerenteIA("transcricao_audio_vazia")
            return texto
        finally:
            db.close()

    def interpretar_audio(
        self,
        *,
        contexto_solicitante: ContextoExecucao,
        conversa_id: str,
        mensagem_id: str,
        identificador_cliente: str,
        audio: bytes,
        mime_type: str,
        nome_publico: str,
    ) -> ResultadoRuntimeAssistente:
        if not identificador_cliente.strip():
            raise ValueError("cliente é obrigatório")
        texto = self.transcrever_audio(
            contexto_solicitante=contexto_solicitante,
            mensagem_id=mensagem_id,
            audio=audio,
            mime_type=mime_type,
        )
        contexto = _contexto_agente(contexto_solicitante)
        entrada = EntradaAtendimento(
            mensagem_id=mensagem_id,
            modalidade=ModalidadeEntrada.AUDIO,
            transcricao=texto,
        )
        return self._interpretar_entrada(
            contexto=contexto,
            conversa_id=conversa_id,
            mensagem_id=mensagem_id,
            identificador_cliente=identificador_cliente,
            texto_interpretacao=entrada.texto_para_interpretacao,
            nome_publico=nome_publico,
            entrada=entrada,
        )

    def registrar_cliente_minimo(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        identificador_cliente: str,
    ) -> ResultadoRuntimeAssistente:
        contexto = runtime_anterior.contexto.contexto_execucao
        db = self._session_factory()
        try:
            with db.begin():
                cliente = ClientesAtendimentoSQLAlchemy(db).registrar_novo(
                    contexto=contexto,
                    canal=runtime_anterior.contexto.canal,
                    identificador_externo=identificador_cliente,
                )
        finally:
            db.close()

        if cliente.cliente_ref is None:
            raise RuntimeError("cliente CRM registrado sem referencia")

        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            customer_context = ContextoClienteAtendimentoSQLAlchemy(db).resolver(
                contexto=contexto,
                cliente_ref=cliente.cliente_ref,
            )
            _auditar_customer_context(
                session=db,
                contexto=contexto,
                customer_context=customer_context,
            )
            uow.commit()
        finally:
            db.close()

        novo_contexto, novo_resultado = self._servico_do_runtime(
            runtime_anterior
        ).concluir_cadastro_cliente(
            contexto_anterior=runtime_anterior.contexto,
            resultado=runtime_anterior.resultado,
            cliente_ref=cliente.cliente_ref,
        )
        novo_contexto = replace(
            novo_contexto,
            customer_context=customer_context,
        )
        return self._tentar_cotacao_do_texto(
            ResultadoRuntimeAssistente(
                contexto=novo_contexto,
                resultado=novo_resultado,
            )
        )

    def aplicar_dados_coletados(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        modalidade=None,
        endereco_texto: str | None = None,
        pagamento=None,
        troco_para: Decimal | None = None,
        cliente_nome: str | None = None,
        momento_pagamento: MomentoPagamentoAtendimento | None = None,
    ) -> ResultadoRuntimeAssistente:
        atualizado = self._servico_do_runtime(runtime_anterior).aplicar_dados_coletados(
            resultado=runtime_anterior.resultado,
            modalidade=modalidade,
            endereco_texto=endereco_texto,
            pagamento=pagamento,
            troco_para=troco_para,
            cliente_nome=cliente_nome,
            momento_pagamento=momento_pagamento,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def responder_oferta(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        aceitar: bool,
    ) -> ResultadoRuntimeAssistente:
        """Reconsulta catálogo atual em escopo antes de aplicar aceite."""
        db = self._session_factory()
        try:
            catalogo_atual = _catalogo(
                db,
                contexto=runtime_anterior.contexto.contexto_execucao,
            )
        finally:
            db.close()
        atualizado = self._servico_do_runtime(runtime_anterior).responder_oferta(
            contexto=runtime_anterior.contexto,
            resultado=runtime_anterior.resultado,
            aceitar=aceitar,
            catalogo=catalogo_atual,
        )
        return self._tentar_cotacao_do_texto(
            ResultadoRuntimeAssistente(
                contexto=runtime_anterior.contexto,
                resultado=atualizado,
            )
        )

    def definir_modalidade(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        modalidade: ModalidadePedidoAtendimento,
    ) -> ResultadoRuntimeAssistente:
        atualizado = self._servico_do_runtime(runtime_anterior).definir_modalidade(
            resultado=runtime_anterior.resultado,
            modalidade=modalidade,
        )
        runtime = ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )
        return self._tentar_cotacao_do_texto(runtime)

    def definir_pagamento(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        metodo: MetodoPagamento,
        valor_para_troco: Decimal | None = None,
        momento: MomentoPagamentoAtendimento | None = None,
        pagador: PagadorAtendimento | None = None,
    ) -> ResultadoRuntimeAssistente:
        atualizado = self._servico_do_runtime(runtime_anterior).definir_pagamento(
            resultado=runtime_anterior.resultado,
            metodo=metodo,
            valor_para_troco=valor_para_troco,
            momento=momento,
            pagador=pagador,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def escolher_opcao_pagamento(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        opcao: str,
        valor_para_troco: Decimal | None = None,
    ) -> ResultadoRuntimeAssistente:
        atualizado = self._servico_do_runtime(
            runtime_anterior
        ).escolher_opcao_pagamento(
            resultado=runtime_anterior.resultado,
            opcao=opcao,
            valor_para_troco=valor_para_troco,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def definir_pagador(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        pagador: PagadorAtendimento,
    ) -> ResultadoRuntimeAssistente:
        atualizado = self._servico_do_runtime(runtime_anterior).definir_pagador(
            resultado=runtime_anterior.resultado,
            pagador=pagador,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def opcoes_pagamento(
        self, runtime_anterior: ResultadoRuntimeAssistente
    ) -> OpcoesPagamentoAtendimento:
        return self._opcoes_pagamento(runtime_anterior.contexto.contexto_execucao)

    def verificar_pagamento_online(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
    ) -> ResultadoRuntimeAssistente:
        """Consulta autoritativa; confirma só se o provedor disser pago."""
        from application.cobranca_online import (
            ErroCobrancaOnline,
            verificar_cobranca_online,
        )

        checkout = runtime_anterior.resultado.checkout
        if checkout is None or checkout.pagamento_id is None:
            return runtime_anterior
        servico = self._servico_do_runtime(runtime_anterior)
        try:
            verificacao = verificar_cobranca_online(
                session_factory=self._session_factory,
                contexto=runtime_anterior.contexto.contexto_execucao,
                pagamento_id=checkout.pagamento_id,
                expira_em=(
                    checkout.cobranca.expira_em
                    if checkout.cobranca is not None
                    else None
                ),
            )
        except ErroCobrancaOnline:
            atualizado = servico.registrar_cobranca_indisponivel(
                resultado=runtime_anterior.resultado,
                status_cobranca="pendente",
            )
            return ResultadoRuntimeAssistente(
                contexto=runtime_anterior.contexto,
                resultado=atualizado,
            )
        if verificacao.status_cobranca == "pago":
            atualizado = servico.registrar_pagamento_online_confirmado(
                resultado=runtime_anterior.resultado
            )
        else:
            atualizado = servico.registrar_cobranca_indisponivel(
                resultado=runtime_anterior.resultado,
                status_cobranca=verificacao.status_cobranca,
            )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def regerar_cobranca_online(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
    ) -> ResultadoRuntimeAssistente:
        """Tentar de novo sem reapresentar cobrança expirada.

        Pendente devolve a mesma cobrança; expirada/cancelada gera
        nova obrigação/referência na mesma forma (nunca a morta com
        validade nova inventada).
        """
        from application.cobranca_online import (
            ErroCobrancaOnline,
            regerar_cobranca_online,
        )
        from core.dominio.enums import PagamentoStatus

        checkout = runtime_anterior.resultado.checkout
        carrinho = runtime_anterior.resultado.carrinho
        if checkout is None or checkout.pagamento_id is None or carrinho is None:
            return runtime_anterior
        pagador = carrinho.pagamento.pagador if carrinho.pagamento else None
        metodo = (
            carrinho.pagamento.metodo
            if carrinho.pagamento is not None
            else checkout.metodo_pagamento
        )
        if metodo is None:
            return runtime_anterior
        try:
            regerada = regerar_cobranca_online(
                session_factory=self._session_factory,
                contexto=runtime_anterior.contexto.contexto_execucao,
                pedido_id=checkout.pedido_id,
                pagamento_id=checkout.pagamento_id,
                metodo=metodo,
                pagador=pagador,
                expira_em=(
                    checkout.cobranca.expira_em
                    if checkout.cobranca is not None
                    else None
                ),
                origem="atendente",
            )
            cobranca = regerada.cobranca
            # Mesma cobrança pendente: preserva a validade original
            # conhecida em vez de exibir uma nova.
            if (
                not regerada.nova_obrigacao
                and cobranca.expira_em is None
                and checkout.cobranca is not None
            ):
                cobranca = replace(cobranca, expira_em=checkout.cobranca.expira_em)
            novo_checkout = replace(
                checkout,
                pagamento_id=regerada.pagamento_id,
                pagamento_status=PagamentoStatus(regerada.pagamento_status),
                pedido_status=regerada.pedido_status,
                cobranca=cobranca,
                cobranca_erro=None,
                idempotente=regerada.idempotente,
            )
        except ErroCobrancaOnline as exc:
            novo_checkout = replace(checkout, cobranca=None, cobranca_erro=str(exc))
        atualizado = self._servico_do_runtime(
            runtime_anterior
        ).registrar_cobranca_atualizada(
            resultado=runtime_anterior.resultado,
            checkout=novo_checkout,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def trocar_forma_pagamento(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        metodo: MetodoPagamento,
        momento: MomentoPagamentoAtendimento,
        idempotency_key: str,
        valor_para_troco: Decimal | None = None,
        pagador: PagadorAtendimento | None = None,
    ) -> ResultadoRuntimeAssistente:
        """Troca forma após checkout sem perder pedido/carrinho/endereço."""
        from application.cobranca_online import trocar_forma_pagamento

        checkout = runtime_anterior.resultado.checkout
        carrinho = runtime_anterior.resultado.carrinho
        if checkout is None or checkout.pagamento_id is None or carrinho is None:
            raise ValueError("checkout_ausente_para_troca")
        pagador_efetivo = pagador or (
            carrinho.pagamento.pagador if carrinho.pagamento else None
        )
        troca = trocar_forma_pagamento(
            session_factory=self._session_factory,
            contexto=runtime_anterior.contexto.contexto_execucao,
            pedido_id=checkout.pedido_id,
            pagamento_id_atual=checkout.pagamento_id,
            metodo=metodo,
            momento=momento,
            idempotency_key=idempotency_key,
            troco_para=valor_para_troco,
            pagador=pagador_efetivo,
            origem="atendente",
        )
        from core.dominio.enums import PagamentoStatus

        novo_checkout = ResultadoCheckoutAssistente(
            pedido_id=troca.pedido_id,
            pedido_status=troca.pedido_status,
            pagamento_id=troca.pagamento_id,
            pagamento_status=PagamentoStatus(troca.pagamento_status),
            metodo_pagamento=troca.metodo,
            estoque_reservado=checkout.estoque_reservado,
            estoque_idempotente=checkout.estoque_idempotente,
            entrega_id=checkout.entrega_id,
            entrega_status=checkout.entrega_status,
            idempotente=troca.idempotente,
            cobranca=troca.cobranca,
            cobranca_erro=troca.cobranca_erro,
        )
        preferencia = PreferenciaPagamentoAtendimento(
            metodo=metodo,
            momento=momento,
            valor_para_troco=valor_para_troco,
            pagador=pagador_efetivo,
        )
        atualizado = self._servico_do_runtime(
            runtime_anterior
        ).registrar_cobranca_atualizada(
            resultado=runtime_anterior.resultado,
            checkout=novo_checkout,
            preferencia=preferencia,
        )
        return ResultadoRuntimeAssistente(
            contexto=runtime_anterior.contexto,
            resultado=atualizado,
        )

    def consultar_endereco_entrega(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        cep: str,
        numero: str,
        endereco_texto: str | None = None,
    ) -> EnderecoSugeridoAtendimento:
        """Consulta Maps da plataforma sem cotar nem salvar endereço."""
        contexto = runtime_anterior.contexto.contexto_execucao
        carrinho = runtime_anterior.resultado.carrinho
        if carrinho is not None and (
            carrinho.tenant_id != contexto.tenant_id
            or carrinho.unidade_id != contexto.unidade_id
        ):
            raise ErroAssistenteAtendimento("recurso_indisponivel")
        db = self._session_factory()
        try:
            return ConsultorEnderecoEntregaGoogleMaps(
                db,
                secret_store=EncryptedSQLAlchemySecretStore(db),
            ).consultar(
                contexto=contexto,
                cep=cep,
                numero=numero,
                endereco_texto=endereco_texto,
            )
        finally:
            db.close()

    def cotar_entrega(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        endereco_texto: str,
        cep: str,
        place_id_confirmado: str | None = None,
        numero_confirmado: str | None = None,
    ) -> ResultadoRuntimeAssistente:
        cliente_ref = runtime_anterior.contexto.cliente.cliente_ref
        if cliente_ref is None:
            raise ValueError("cliente canônico obrigatório antes da cotação")
        contexto = runtime_anterior.contexto.contexto_execucao
        db = self._session_factory()
        uow = UnitOfWorkV1.adotar_session(db)
        try:
            secret_store = EncryptedSQLAlchemySecretStore(db)
            cotacao = CotadorEntregaAssistenteGoogleMaps(
                db,
                secret_store=secret_store,
            ).cotar(
                contexto=contexto,
                cliente_ref=cliente_ref,
                endereco_texto=endereco_texto,
                cep_informado=cep,
                place_id_confirmado=place_id_confirmado,
                numero_confirmado=numero_confirmado,
            )
            EncryptedSQLAlchemyAddressStore(db).armazenar_validado(
                contexto=contexto,
                cliente_id=cliente_ref,
                endereco_formatado=cotacao.endereco_formatado,
                cep=cotacao.cep,
                place_id=cotacao.place_id,
                numero=cotacao.numero,
                latitude=Decimal(str(cotacao.latitude)),
                longitude=Decimal(str(cotacao.longitude)),
            )
            uow.commit()
            customer_context = ContextoClienteAtendimentoSQLAlchemy(db).resolver(
                contexto=contexto,
                cliente_ref=cliente_ref,
            )
        except Exception:
            uow.rollback()
            raise
        finally:
            db.close()

        contexto_atualizado = replace(
            runtime_anterior.contexto,
            customer_context=customer_context,
        )
        atualizado = self._servico_do_runtime(runtime_anterior).aplicar_cotacao_entrega(
            contexto=contexto_atualizado,
            resultado=runtime_anterior.resultado,
            cotacao=cotacao,
        )
        return ResultadoRuntimeAssistente(
            contexto=contexto_atualizado,
            resultado=atualizado,
        )

    def usar_ultimo_endereco_salvo(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
    ) -> ResultadoRuntimeAssistente:
        cliente_ref = runtime_anterior.contexto.cliente.cliente_ref
        if cliente_ref is None:
            raise ValueError("cliente canônico obrigatório para endereço salvo")
        contexto = runtime_anterior.contexto.contexto_execucao
        db = self._session_factory()
        try:
            customer_context = runtime_anterior.contexto.customer_context
            if customer_context is None:
                customer_context = ContextoClienteAtendimentoSQLAlchemy(db).resolver(
                    contexto=contexto,
                    cliente_ref=cliente_ref,
                )
            referencia = customer_context.ultimo_endereco_ref
            if referencia is None:
                raise LookupError("cliente_sem_endereco_salvo")
            endereco = EncryptedSQLAlchemyAddressStore(db).resolver(
                contexto=contexto,
                cliente_id=cliente_ref,
                referencia=referencia,
            )
        finally:
            db.close()
        resultado_confirmado = runtime_anterior.resultado
        if resultado_confirmado.carrinho is not None:
            resultado_confirmado = replace(
                resultado_confirmado,
                carrinho=replace(
                    resultado_confirmado.carrinho,
                    endereco_solicitado=endereco.endereco_formatado,
                    endereco_cep_solicitado=endereco.cep,
                    endereco_sugerido=None,
                    endereco_confirmado=True,
                ),
            )
        return self.cotar_entrega(
            runtime_anterior=ResultadoRuntimeAssistente(
                contexto=replace(
                    runtime_anterior.contexto,
                    customer_context=customer_context,
                ),
                resultado=resultado_confirmado,
            ),
            endereco_texto=endereco.endereco_formatado,
            cep=endereco.cep,
            place_id_confirmado=endereco.place_id,
            numero_confirmado=endereco.numero or None,
        )

    def recuperar_contexto_handoff(
        self,
        *,
        contexto_solicitante: ContextoExecucao,
        conversa_id: str,
    ) -> dict[str, str | int | bool] | None:
        if not conversa_id.strip():
            raise ValueError("conversa_id_obrigatorio")
        contexto = _contexto_agente(contexto_solicitante)
        return self._handoff.ultimo_contexto(
            contexto=contexto,
            conversa_id=conversa_id,
        )

    def confirmar(
        self,
        *,
        runtime_anterior: ResultadoRuntimeAssistente,
        confirmacao_cliente: bool,
        fingerprint_confirmado: str,
        metodo: MetodoPagamento,
        idempotency_key: str,
    ) -> ResultadoAtendimento:
        return self._servico_do_runtime(runtime_anterior).confirmar(
            contexto=runtime_anterior.contexto,
            resultado=runtime_anterior.resultado,
            confirmacao_cliente=confirmacao_cliente,
            fingerprint_confirmado=fingerprint_confirmado,
            metodo=metodo,
            idempotency_key=idempotency_key,
        )


def novo_contexto_solicitante(
    *,
    tenant_id: str,
    unidade_id: str,
    usuario_id: str,
    papeis,
    permissoes,
) -> ContextoExecucao:
    """Helper restrito a testes/composições sem uma IdentidadeUsuario disponível."""

    return ContextoExecucao(
        tenant_id=tenant_id,
        unidade_id=unidade_id,
        usuario_id=usuario_id,
        papeis=frozenset(papeis),
        permissoes=frozenset(permissoes),
        correlation_id=str(uuid4()),
        solicitado_em=datetime.now(timezone.utc),
        origem="assistente_atendimento.runtime",
        unidades_permitidas=frozenset({unidade_id}),
    )
