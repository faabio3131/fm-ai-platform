# Kordena — Cobrança Cakto em produção: evidência (19/12/2026)

Registro de conferência **somente leitura**. Nenhum merge, deploy, alteração de
configuração, reprocessamento ou chamada ao painel da Cakto foi feito.

## Fontes conferidas

- Código: `production@b3fe256c5cafa42787881e8648c8cf5d1b6ceadf` (servidor de
  produção no mesmo SHA, sem marcador de falha de deploy).
- Banco de produção: consultas `SELECT` dentro de `BEGIN READ ONLY ... ROLLBACK`.
  Nenhum dado pessoal, segredo ou corpo de webhook foi lido ou registrado aqui.
- Cronograma: `docs/finalization/KORDENA_CRONOGRAMA_MESTRE_FINALIZACAO_V1_COMERCIAL_v2.0.md`.
- Desenho: `docs/commercial-platform/KORDENA_CAKTO_INTEGRACAO_DESIGN_2026-12-14.md`.

## O que está ligado

| Item | Estado em 19/12/2026 | Onde |
|---|---|---|
| Conta provedora CAKTO | `active`, ambiente `production`, `supports_webhooks = true`, último teste `pass` | `fm_billing_provider_accounts_v1` |
| Regras de rota de cobrança | 2 | `fm_billing_routing_policies_v1` |
| Rota do webhook | `POST /v1/commercial/billing/webhooks/{provider_account_id}` | `http_api/commercial_billing_webhooks.py:58` |
| Provedor Cakto | segredo do webhook obrigatório, falha fechada sem segredo | `infra/comercial/cakto_kordena.py:205` |
| Compra direta (conta criada pela compra) | código presente | `application/commercial_external_purchase.py:70` |
| Aceite jurídico | `FM_LEGAL_ACCEPTANCE_ENFORCEMENT=1` no contêiner da API | `http_api/legal_acceptance.py:37` |
| Termos 1.2 com dados da FM TECNOLOGIA IA LTDA | publicados | PR #274 |

## Eventos recebidos (15/12/2026, horário de Brasília)

| Recebido | Evento Cakto | Resultado | Assinatura válida |
|---|---|---|---|
| 17h13 | `purchase_approved` | `verified`, nunca processado | sim |
| 17h14 | `pix_gerado` | `verified`, nunca processado | sim |
| 17h36 | `purchase_approved` | `dead_letter` (`BillingValidationError`) | sim |
| 17h42 | `purchase_approved` | `processed` → `subscription_active` às 18h19 | sim |
| 18h24 | `refund` | `processed` → `subscription_canceled` | sim |
| 18h24 | `subscription_canceled` | `processed` → `subscription_canceled` | sim |

Assinaturas comerciais no banco: 1, estado `canceled` (a compra de teste ativou e
o reembolso cancelou).

A correção que destravou o processamento é a PR #272 (`267c17d9`, 15/12/2026
17h24 BRT: detach da inbox do webhook antes do commit da sessão).

## O que ainda não foi confirmado

- **Criação da conta e envio do link de acesso após a compra.** A assinatura
  ficou ativa, mas a etapa de compra direta (conta nova e link de acesso por
  e-mail) não foi verificada no servidor nesta conferência.

## Pendências

- **3 eventos da primeira tentativa** (as três primeiras linhas da tabela) ficaram
  sem efeito. Não reprocessar sem decisão do Fábio: um reprocessamento de
  `purchase_approved` pode reativar uma compra que já foi reembolsada.
- **Botões de compra** nos sites do Kordena e da FM: aguardam decisão do Fábio.
- Revisão por advogado: dispensada pelo Fábio em 19/12/2026.
