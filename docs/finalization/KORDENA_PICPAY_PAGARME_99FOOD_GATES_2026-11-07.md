# Kordena V1 — Pagamentos PicPay/Pagar.me + transporte 99Food (07/11/2026)

## Identidade da entrega
- Base **production**: commit \`d5c3af116ff51d99d83b758dc0aecb1edbe2323d\` (PR #247; Contabo ativo).
- Pré-requisito em GitHub **Draft PR #248**: Asaas Pix/cartão, commit \`3c0d6ac31199647493d1704d302af5af0172a413\`.
- Branch desta entrega: \`feat/kordena-picpay-pix-operacional-20261107\`, construída sobre cherry-pick da #248. Publicar como **PR empilhada em cima da branch da #248**, NÃO diretamente em production. Não há autorização de merge/deploy.
- Status desta entrega: **implementação interna com testes simulados**, não homologação de fornecedores nem transação financeira real.

## PicPay Pix V1.5
1. \`core/pagamentos/picpay.py\`: cliente REST HTTPS sandbox e produção, OAuth2 token por requisição, criação Pix via POST /charge/pix, leitura GET /charge/{merchantChargeId}, ID externo UUID determinístico, verificações de saldo original em centavos, modalidade Pix e refund parcial/integral, payload Pix/QR, token do webhook com comparação de tempo constante. Não armazena CPF/QR além da resposta de operação.
2. \`infra/pagamentos/picpay_runtime.py\`: credenciais client_id, client_secret, webhook_token em Vault cifrado por tenant/unidade e configuração de serviço. Proíbe produção sem homologação documentada.
3. \`application/pdv_picpay.py\`: grava vínculo no ledger canônico **antes** de enviar POST, evitando segunda cobrança em replays e timeout. Consulta autenticada promove saldo e venda (com efeitos de estoque) por UoW; estorno incremental reconciliado por status GET. Webhook somente gatilho após validação de token + consulta financeira independente.
4. \`http_api/pdv.py\` e \`http_api/app.py\`: caixa autenticado e webhook financeiro escopado pelo ID canônico; não aceita tenant vindo do body.
5. \`web/src/features/pdv\`: opção PicPay apenas no Pix, exibe QR/copia-cola e status. Abre Pix sem pedir cartão.
6. O adapter não tenta GET prévio para cobrança ainda inexistente (GET pode retornar 422); POST inicial ocorre apenas após reserva durável na application. Replays executam somente GET; erros de resultado indeterminado não desencadeiam nova cobrança.
7. Fontes oficiais: https://developers-business.picpay.com/pix/docs/authentication ; https://developers-business.picpay.com/pix/docs/api/charge-pix ; https://developers-business.picpay.com/pix/docs/api/find-charge ; https://developers-business.picpay.com/pix/docs/webhook .

## Pagar.me checkout, estorno e webhook V5
1. \`core/pagamentos/pagarme.py\`: REST HTTPS autenticado Basic (secret_key), POST /paymentlinks para compra única \`type=order\`, método Pix ou credit_card, total em centavos, URL hospedada em domínio permitido, GET /paymentlinks com nome+referência e validação do carrinho. GET /orders?code=... confere pedido, charge e valor capturado. GET /charges/{charge_id} é a fonte financeira independente para conciliar estorno.
2. Estorno parcial/integral por DELETE /charges/{charge_id}, com valor em centavos e envio de \`Idempotency-Key\`; depois do DELETE o adapter consulta novamente a charge e só considera o estorno confirmado quando o valor/estado retornado confere com o pedido. Estados sem evidência financeira permanecem pendentes e não alteram o ledger. A documentação de idempotência consultada descreve criação de pedidos; o comportamento do header especificamente em DELETE de estorno ainda exige confirmação em sandbox.
3. \`infra/pagamentos/pagarme_runtime.py\`: \`api_key\` e \`webhook_token\` carregados do Vault cifrado no escopo tenant/unidade/serviço; produção bloqueada sem homologação/evidência.
4. \`application/pdv_pagarme.py\`: vínculo determinístico antes do POST; bloqueio de concorrência por linha do pagamento durante estorno; idempotência local, chave por operação e envio de \`Idempotency-Key\` como defesa adicional; \`registrar_estorno\` só após GET independente; eventos \`order.paid\`, \`charge.refunded\` e \`charge.partial_canceled\` com deduplicação por ID de evento e reconciliação cumulativa. Venda/estoque só são confirmados após GET positivo; não recebe PAN/CVV.
5. \`http_api/pdv.py\` expõe estorno autenticado com permissão \`PAGAMENTO_ESTORNAR\`; \`http_api/app.py\` recebe callback por tenant/unidade/serviço e token secreto no caminho HTTPS. Formato de URL para registrar no painel: \`https://<api-host>/webhooks/pagarme/<tenant_id>/<unidade_id>/pix/<webhook_token>\` ou \`/cartao/<webhook_token>\`. O callback não confia no payload como prova de pagamento: reconsulta a API do Pagar.me.
6. A documentação pública V5 consultada documenta eventos e endpoints de cobrança, mas não documenta um cabeçalho de assinatura HMAC para esses callbacks. A página antiga de \`X-Hub-Signature\` identifica explicitamente que pertence à V3 e direciona para a referência V5; não aplicamos essa assinatura antiga por suposição. Portanto o Kordena não inventa nem afirma uma assinatura do PSP: usa token secreto por unidade no endpoint, HTTPS, escopo tenant/unidade e consulta financeira independente. O token deve ser configurado no Vault e a URL correspondente no painel Pagar.me.
7. Fontes oficiais: https://docs.pagar.me/reference/criar-link ; https://docs.pagar.me/reference/obter-links ; https://docs.pagar.me/reference/listar-pedidos ; https://docs.pagar.me/reference/obter-cobran%C3%A7a ; https://docs.pagar.me/reference/cancelamento-de-pedido-1 ; https://docs.pagar.me/reference/vis%C3%A3o-geral-sobre-webhooks .
8. **Limite externo restante**: os fluxos internos estão implementados e cobertos por HTTP fakes; ainda é necessária homologação real em sandbox com credenciais do estabelecimento, callbacks registrados no painel e conferência de respostas reais. Não houve transação financeira real.

## 99Food — transporte de contrato oficial
1. **Já existente**: domínio \`Food99PartnerAdapter\`, Open Delivery normalizado, evento/polling, ACK, pedido, confirmar, rejeitar, status, cancelar, isolamento, inbox/outbox, deduplicação e UoW.
2. **Novo** \`infra/marketplaces/food99_runtime.py\`: factory conectável ao runtime comercial \`AplicacaoMarketplacesWebV1\`, utilizando rotas e autenticação somente quando fornecidas e formalmente aprovadas no manifesto oficial do parceiro; URLs HTTPS em allowlist de host da plataforma, validação de paths, configuração do cancelamento, e API token no Vault cifrado por unidade. Sem URL de parceiro inventada. Contrato inválido/missing => bloqueio fail-closed.
3. **Novo**: factory padrão é habilitada apenas quando \`FM_AI_99FOOD_APPROVED_CONTRACT_REF\` e \`FM_AI_99FOOD_ALLOWED_HOSTS\` estão configuradas e a flag \`FM_AI_99FOOD_ADAPTER_V1\` está liberada; readiness exige \`homologada\` e evidência exata.
4. **Manifesto da unidade**: o catálogo agora exige \`base_url\`, \`contrato\`, \`versao\`, \`auth_scheme\`, \`rota_polling\`, \`rota_acknowledgment\`, \`rota_pedido\`, \`rota_confirmar\`, \`rota_pronto\`, \`rota_cancelar\`, \`cancel_motivo_field\` e credencial \`api_token\`; opcionais \`rota_preparando\`, \`rota_despachar\`, \`rota_entregar\`, \`cancel_code_field\`/\`cancel_code\`. Os valores continuam sendo obtidos exclusivamente no contrato oficial do parceiro.
5. A página pública da 99Food direciona ao portal de desenvolvedor, mas a documentação técnica detalhada exige sessão autenticada: https://developer-food.99app.com/pt-BR/home . O registro público Open Delivery indica pedidos como prontos para integrar e logística ainda em desenvolvimento. **Não é possível afirmar transporte 100% homologado sem o contrato privado, credenciais e sandbox do parceiro.** Se o contrato exigir OAuth/HMAC/protocolo proprietário, o runtime será ampliado; nenhum endpoint foi adivinhado.

## Testes e certificação
- Matriz backend integrada (PDV/Asaas/PicPay/Pagar.me/marketplaces/admin) **114 passed, 0 failed**, em 111,69 s, no worktree isolado em 07/11/2026.
- Bateria específica Pagar.me + Vault + gates 99Food **15 passed, 0 failed**; inclui 8 testes HTTP de checkout/estorno/webhook, 4 de isolamento Vault e 3 de manifesto/allowlist.
- Pagar.me HTTP FastAPI/banco de teste: Pix/cartão, checkout hospedado, GET de order/charge, webhook \`order.paid\`, \`charge.partial_canceled\` e \`charge.refunded\`, token inválido, replay, estorno parcial/integral, chave idempotente, concorrência e divergência de valor.
- Vault Pagar.me: isolamento de api_key e webhook_token por tenant/unidade/método, ausência de configuração, referência cruzada e bloqueio de produção não homologada.
- 99Food: catálogo exige manifesto/credencial; testes bloqueiam contrato não aprovado, host fora da allowlist e auth scheme não implementado. Testes de domínio marketplace existentes seguem na matriz integrada.
- PicPay REST+HTTP **13 passed** na bateria anterior após correção de POST inicial; não houve alteração do adapter PicPay nesta etapa.
- Ruff nos módulos alterados: **All checks passed**; \`git diff --check\`: aprovado.
- Frontend Next.js **npm run build**: build anterior concluído com 43 rotas; esta etapa não alterou o frontend.
- **CI GitHub da nova PR ainda é gate pendente**; a matriz local não substitui o CI executado no SHA publicado.
- Sem provedores externos reais nos testes: nenhum dinheiro movimentado, nenhum segredo da empresa incluído.

## Gates externos do estabelecimento e do parceiro (não simular)
- PicPay: credenciamento, client_id/client_secret/token webhook por unidade, sandbox e credenciais de produção aprovadas, endpoint webhook, payloads reais e estorno oficial.
- Pagar.me: conta, sk_test/sk_live, API V5 do ambiente correspondente, permissões ao checkout Pix/cartão, sandbox reais, eventos e estornos.
- 99Food: credenciamento e certificação de integrador, documentação técnica oficial/sandbox, rotas reais, método de assinatura/autenticação, token e permissões do lojista por unidade; assinar e aprovar manifesto pelo operador antes de habilitar.
- Não efetuar merge para production nem deploy automático Contabo antes de aprovação técnica, rollback preparado e autorização do diretor.

**Resultado correto:** os fluxos de cobrança de PicPay/Pagar.me e a infraestrutura configurável de pedidos 99Food estão programados; ainda não é correta uma alegação de homologação de ponta a ponta em produção, nem de suporte a todo tipo de estorno/pagamento para todo PSP.
