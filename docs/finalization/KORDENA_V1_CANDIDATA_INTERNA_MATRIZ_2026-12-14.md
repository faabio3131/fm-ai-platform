# Kordena V1 — Candidata consolidada e matriz de aceite interno

## Base e escopo

- Base da composição: produção `4d0b2c82` (já contém #262 → `e7c15c7` e #263 → `4d0b2c8`, inclusive a compra direta pela Cakto que cria a conta e o cancelamento no fim do ciclo pago). A primeira composição (#269) partiu de `b5b74dcc` e ficou só para revisão; esta reconciliação a substitui sem subir a #269 por cima.
- Deltas reconciliados sobre a produção: caixa #264 `988e199`, limites #265 `da176e9`, renovação atômica da Cakto #266 `994fb5a`, painel de uso de IA #267 `b8703ba`, Pagar.me #268 `67948d3`, mais esta matriz e o teste SQL de compras a pagar trazidos da composição `182d1f6`.
- As linhas originais ficam preservadas. Esta composição não muda flags, segredos, estado de produção, provedores, dados de clientes ou regras de liberação. CI deve ser reconfirmada no SHA da composição; resultados das linhas de origem não se transferem.
- Fonte normativa da separação: [gates internos vs. externos](KORDENA_V1_GATES_CONSTRUCAO_INTERNA_VS_EXTERNA_2026-11-06.md). Este documento complementa esse inventário, não decreta equivalência com todos os requisitos da V1.

## Matriz interna: o que a prova cobre

| Jornada | Evidência e entrada do usuário | Próximo aceite interno |
|---|---|---|
| Caixa de turno | Contrato HTTP de abertura, movimento e fechamento; conferência anterior invalida após sangria/suprimento | CI exact-head e jornada integrada com venda/fechamento |
| Limites e painel | Criação de unidade/usuário, cota de IA e painel do proprietário; suíte de autorização, reset de contexto e UI | Revalidar regressão, concorrência no PostgreSQL e browser no SHA composto |
| Renovação/estorno | Fixtures da Cakto para transições/idempotência; cenário Pagar.me de confirmação do delta sem mudança de regra | F14-B no SHA composto; nenhuma cobrança real |
| Compras/fornecedores | WP-031G: domínio de fornecedor, vínculo de insumo, pedido, aprovação, recebimento e devolução. Teste novo compõe repositórios SQL reais de compras, estoque e obrigação fiscal; reabre a sessão, repete, verifica um único movimento e isolamento | Disponibilizar e testar na aplicação o cadastro/edição de fornecedor e o ciclo de criar, aprovar e receber compra. O workspace fiscal consultado só lê esses registros; a entrada de NF-e em estoque não equivale a esse ciclo |
| Contas a pagar de compras | WP-031H: obrigação durável, ajustes, saldo aberto e separação de recebíveis/vendas. O teste composto verifica que não aparece pagamento, obrigação de venda ou venda financeira | Provar, pelo fluxo operacional, vencimento, baixa parcial/total e conciliação do pagamento a fornecedor. Não dar baixa via ajuste fiscal |
| Contas a receber | Checkout, registro de pagamento, projeções e reconhecimento de vendas têm testes (WP-018/F14-B) | Demonstrar a carteira operacional: vencimentos, recebimentos parciais/totais, reversão e conciliação com a venda canônica. Não confundir pagamento pendente com carteira completa |
| Caixa realizado e projetado | Turno e dashboard de vendas já possuem funções e provas parciais | Unificar saldo inicial, entradas/saídas realizadas e vencimentos de títulos por período/unidade, sem duplicar venda, baixa ou transferência; testar atraso, parcial, estorno e filtro de período |

## Critério de saída

1. CI integral do SHA da candidata e trilha reproduzível de testes internos, com banco descartável e dados sintéticos.
2. Fechamento das lacunas de autoridade e interface acima sem duplicar o ledger existente; desenhar composição de recebíveis/contas a pagar e projeção antes de introduzir tabelas ou rotas.
3. Não classificar testes de domínio, inventário de readiness ou a presença de uma rota como prova de jornada web completa.
4. Homologações de Cakto e direitos das contas reais são etapas comerciais posteriores e não travam a construção ou a certificação interna.
5. Manter revisão separada de qualquer autorização de integração canônica e promoção de produção. Esta candidata não é um release.
