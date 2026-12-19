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

## Compra de ponta a ponta

- **Criação da conta e envio do link de acesso após a compra: funcionando**,
  pela palavra do Fábio em 19/12/2026 ("já fizemos esse teste, já está
  funcionando"). A conferência só de leitura deste registro viu a assinatura
  ativar; a conta e o link foram confirmados por ele, não pelo servidor.

## Pendências

- **3 eventos da primeira tentativa** (as três primeiras linhas da tabela) ficaram
  sem efeito. Não reprocessar sem decisão do Fábio: um reprocessamento de
  `purchase_approved` pode reativar uma compra que já foi reembolsada.
- **Botões de compra:** publicados em 19/12/2026 nos sites do Kordena
  (kordena-site #7) e da FM (fm-site-novo #35), com os 8 checkouts.

## Painel da Cakto (conferido em 19/12/2026, só leitura)

- 8 produtos KORDENA ativos com os preços da grade (R$ 199/299/499/899 por mês;
  R$ 1.990/2.990/4.990/8.990 por ano).
- Webhook "Kordena produção" ativo, apontando para
  `/v1/commercial/billing/webhooks/` da API de produção, com os 8 produtos e os
  eventos de compra aprovada, reembolso, chargeback e assinatura (cancelada,
  renovada, renovação recusada, pausada, reativada, atrasada, recuperada) e
  chave secreta preenchida.
- Log de entregas da Cakto coincide com o banco: as 3 primeiras entregas de 15/12
  voltaram erro 500 (antes da #272); as 3 seguintes voltaram 202.
- Minhas Vendas: 1 venda (a de teste), reembolsada.
- O aviso "Valide seu cadastro para sacar o dinheiro das suas vendas" trata do
  saque; a compra de teste foi aprovada com ele presente.
