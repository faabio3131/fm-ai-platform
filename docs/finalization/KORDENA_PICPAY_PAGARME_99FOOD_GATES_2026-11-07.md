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

## Pagar.me checkout hospedado V5
1. \`core/pagamentos/pagarme.py\`: REST HTTPS autenticado Basic (secret_key), POST /paymentlinks para compra única \`type=order\`, método Pix ou credit_card, total em centavos, no máximo uma sessão/uma sessão paga, URL hospedada em domínio permitido, GET /paymentlinks com nome+referência e validação do carrinho. GET /orders?code=... confere o pedido, charge e valor capturado integralmente. Link ativo **jamais** significa venda paga.
2. \`infra/pagamentos/pagarme_runtime.py\`: api_key de Vault cifrado no escopo, ambiente e evidência de homologação.
3. \`application/pdv_pagarme.py\`: grava vínculo determinístico antes de POST, resiste a retries, confirma venda/estoque somente após consulta financeira positiva do pedido e charge; não recebe PAN/CVV.
4. \`http_api/pdv.py\` e \`web/src/features/pdv\`: iniciar checkout e verificar; cartão e Pix usam hospedagem oficial.
5. Fontes oficiais: https://docs.pagar.me/reference/criar-link ; https://docs.pagar.me/reference/obter-links ; https://docs.pagar.me/reference/listar-pedidos ; https://docs.pagar.me/reference/obter-cobran%C3%A7a .
6. **Limitação ainda existente**: estorno Pagar.me V5 por API, assinatura de webhook V5 e seus eventos exigem certificação adicional do contrato e regressão de estados reais. A consulta autenticada pelo caixa é funcional, não depende de webhook para a confirmação normal; não se deve declarar captura e estorno completos em todos os cenários do provedor.

## 99Food — transporte de contrato oficial
1. **Já existente**: domínio \`Food99PartnerAdapter\`, Open Delivery normalizado, evento/polling, ACK, pedido, confirmar, rejeitar, status, cancelar, isolamento, inbox/outbox, deduplicação e UoW.
2. **Novo** \`infra/marketplaces/food99_runtime.py\`: factory conectável ao runtime comercial \`AplicacaoMarketplacesWebV1\`, utilizando rotas e autenticação somente quando fornecidas e formalmente aprovadas no manifesto oficial do parceiro; URLs HTTPS em allowlist de host da plataforma, validação de paths, configuração do cancelamento, e API token no Vault cifrado por unidade. Sem URL de parceiro inventada. Contrato inválido/missing => bloqueio fail-closed.
3. **Novo**: factory padrão é habilitada apenas quando \`FM_AI_99FOOD_APPROVED_CONTRACT_REF\` e \`FM_AI_99FOOD_ALLOWED_HOSTS\` estão configuradas e a flag \`FM_AI_99FOOD_ADAPTER_V1\` está liberada; readiness exige \`homologada\` e evidência exata.
4. **Manifesto da unidade**: \`base_url\`, \`contrato\`, \`versao\`, \`auth_scheme\` (bearer ou x-api-key após validação com parceiro), \`rota_polling\`, \`rota_acknowledgment\`, \`rota_pedido\`, \`rota_confirmar\`, \`rota_pronto\`, \`rota_cancelar\`, opcionais \`rota_preparando\`, \`rota_despachar\`, \`rota_entregar\`; \`cancel_motivo_field\`, opcional \`cancel_code_field\`/\`cancel_code\`; credencial opcional \`api_token\` no catálogo, mas obrigatória para ativação.
5. A 99Food publica a Open Platform, sandbox e fluxo de certificação da integradora, mas a documentação de rotas e autenticação por parceiro não está pública nem conectada: https://developer-food.99app.com/pt-BR/home . **Não é possível afirmar transporte 100% homologado sem esses contratos.** Esquemas adicionais (OAuth/HMAC/protocolo proprietário) precisam de adaptação ao contrato recebido; nenhum endpoint foi adivinhado.

## Testes e certificação
- Backend combinado (PDV/Asaas/PicPay/Pagar.me/marketplaces/admin) **142 passed, 1 warning, 0 failed**; rerun no worktree isolado em 07/11/2026.
- Marketplace/admin configuráveis em conjunto **84 passed, 1 warning, 0 failed** (subconjunto da certificação).
- PicPay REST+HTTP **13 passed, 1 warning, 0 failed** após correção de POST inicial.
- Ruff nos módulos novos: **All checks passed**.
- Frontend Next.js **npm run build**: compilação, TypeScript e 43 rotas concluídas com código anterior a ajuste cosmético final; verificação final de tsc+lint é gate pendente, sem pagamento real.
- Testes unitários Pix PicPay com HTTPX Fake: OAuth2, Pix, GET, refund, valores, spoof de webhook, validação de CPF e referência.
- E2E HTTP FastAPI/banco de teste PicPay: pedido→cobrança→GET→venda, repeat, webhook fraudado, estorno incremental, falta de Vault, valor divergente.
- E2E HTTP FastAPI/banco de teste Pagar.me: Pix/cartão, hosted checkout, duplicate-resistant, orders/charges GET, valores divergentes, falta de Vault.
- Testes 99Food: contrato aprovado/ausente, host, rotas, autorização, cancelamento, tenant isolation, polling/ACK/consulta/comando.
- Certificação final: inspecionar saída de pytest, Ruff, Next.js build e CI GitHub no HEAD publicado. **Resultados passados da QA local não substituem o CI da nova PR.**
- Sem provedores externos reais nos testes: nenhum dinheiro movimentado, nenhum segredo da empresa incluído.

## Gates externos do estabelecimento e do parceiro (não simular)
- PicPay: credenciamento, client_id/client_secret/token webhook por unidade, sandbox e credenciais de produção aprovadas, endpoint webhook, payloads reais e estorno oficial.
- Pagar.me: conta, sk_test/sk_live, API V5 do ambiente correspondente, permissões ao checkout Pix/cartão, sandbox reais, eventos e estornos.
- 99Food: credenciamento e certificação de integrador, documentação técnica oficial/sandbox, rotas reais, método de assinatura/autenticação, token e permissões do lojista por unidade; assinar e aprovar manifesto pelo operador antes de habilitar.
- Não efetuar merge para production nem deploy automático Contabo antes de aprovação técnica, rollback preparado e autorização do diretor.

**Resultado correto:** os fluxos de cobrança de PicPay/Pagar.me e a infraestrutura configurável de pedidos 99Food estão programados; ainda não é correta uma alegação de homologação de ponta a ponta em produção, nem de suporte a todo tipo de estorno/pagamento para todo PSP.
