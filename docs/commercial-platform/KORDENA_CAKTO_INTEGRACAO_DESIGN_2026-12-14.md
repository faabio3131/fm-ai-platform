# Kordena × Cakto — integração de assinaturas (design, 14/12/2026)

## Objetivo
Uma compra paga na Cakto de qualquer uma das 8 ofertas do Kordena (4 planos ×
mensal/anual) ativa o plano certo no Kordena. Renovação estende o período,
atraso marca a assinatura em atraso, e cancelamento, reembolso ou chargeback
desligam o acesso.

## Decisão de arquitetura
A Cakto entra como **adapter do contrato provider-neutral** (KCA-09) e usa o
pipeline já certificado de webhooks (KCA-10: inbox cifrada, idempotência,
ordem, retry, dead letter, replay) e o Subscription Engine (KCA-08) como única
autoridade de estado e entitlement. Mesmo padrão do adapter do Mercado Pago
(`infra/comercial/mercado_pago_subscriptions.py`).

Isto revê a nota do KCA-09B ("Cakto permanece fora do BillingProvider central;
eventual integração é canal de venda"). O ADR-KCA-008 já previa IDs da Cakto
como referências externas; manter um canal paralelo duplicaria inbox,
idempotência e reconciliação, o que o KCA-11 proíbe ("sem criar billing
paralelo"). As superfícies provider-neutral continuam sem citar a Cakto
(fitness KCA-09/09B/10 passam); o nome concreto fica só em `infra/`.

## Fluxo do cliente
1. O cliente cria a conta no Kordena (cadastro público + teste, KCA-06/07).
2. No app (conta/paywall) escolhe o plano e a periodicidade → `POST
   /v1/commercial/access/checkout` cria a assinatura `PENDING` e o adapter
   devolve o link da oferta na Cakto com `email` e `sck` preenchidos.
3. O cliente paga na Cakto **com o mesmo e-mail da conta**.
4. A Cakto envia o webhook; o pipeline KCA-10 ativa a assinatura e projeta o
   entitlement (limites da PR 262 passam a valer pelo plano).

Compra feita direto no link da Cakto, sem conta, ou com outro e-mail, não
encontra vínculo: o evento fica em retry e depois em dead letter, visível na
administração, sem tocar em nenhuma assinatura. O replay administrativo
existente resolve depois que o vínculo for criado.

## Vínculo compra ↔ assinatura
A Cakto só cria a assinatura dela depois do pagamento, então não há id externo
no checkout. A referência é determinística:
`cakto:<price_id>:<sha256(e-mail normalizado)>`.
- Checkout grava a referência para a assinatura pendente.
- Todo webhook calcula a mesma referência a partir do produto e do e-mail.
- Outro produto (outro plano/periodicidade) gera outra referência → sem efeito.
- O e-mail não é persistido em claro na referência nem nos metadados.

## Ofertas
Tabela fixa em `OFERTAS_KORDENA_CAKTO_2026_12` (produto Cakto, código da oferta,
`price_id` do catálogo, plano, meses, link), igual a
`kordena/ofertas-kordena-cakto-command-2026-12-14.md`. Pode ser trocada sem
deploy de código por `FM_KORDENA_CAKTO_OFFERS_JSON`; links fora de
`https://pay.cakto.com.br` são recusados.

## Autenticação dos webhooks
- Preferencial: `X-Cakto-Signature: v1=<hmac-sha256>` sobre
  `{X-Cakto-Timestamp}.{corpo cru}`, com tolerância de 5 minutos.
- Sem cabeçalho: comparação em tempo constante do campo `secret` do corpo.
- Credencial da conta provider: o segredo do webhook (texto puro ou JSON
  `{"webhook_secret": "..."}`), guardado no vault como as demais.
- Id do evento = `<evento>:<data.id>`, porque a mesma ordem gera compra e
  depois reembolso.
- Webhook V2 (`data` em lista) usa a primeira ordem.

## Mapeamento de eventos
| Cakto | Canônico | Efeito |
|---|---|---|
| `purchase_approved` | `subscription_active` + período | PENDING → ACTIVE |
| `subscription_renewed` | `subscription_renewed` + período | estende |
| `subscription_late`, `subscription_renewal_refused` | `subscription_past_due` | em atraso |
| `subscription_late_recovered`, `subscription_resumed` | `subscription_active` | reativa |
| `subscription_paused` | `subscription_suspended` | suspende |
| `subscription_canceled`, `refund`, `chargeback` | `subscription_canceled` | cancela |

Outros eventos (`purchase_refused`, `pix_gerado`...) não devem ser assinados no
painel da Cakto; se chegarem, vão para dead letter sem efeito.

Ordem: `provider_sequence = milissegundos × 10 + prioridade`, para que uma
renovação nunca seja descartada como fora de ordem por uma compra no mesmo
instante e um reembolso sempre vença a compra que estorna.

## Mudança provider-neutral no KCA-10
`_apply_subscription_event` para `subscription_renewed`:
- se a assinatura estiver PAST_DUE ou SUSPENDED, reativa antes de renovar
  (renovação paga encerra o atraso);
- se o pagamento chegou antes do fim do período, o novo período começa no fim
  do atual e mantém a duração paga (antes falhava por sobreposição e a
  assinatura ficaria sem renovar).

## Fora do escopo desta entrega
- Configuração em produção (conta provider CAKTO, rota de cobrança, webhook no
  painel da Cakto, segredo): depende do sim do Fábio.
- Cancelamento mantém acesso até o fim do período pago: hoje cancela na hora,
  porque não existe rotina que encerre assinaturas agendadas no fim do período.
- Troca de plano: a Cakto exige nova compra e cancelamento da antiga; a compra
  de outro plano fica em dead letter para tratamento manual.
- Unidade extra do plano Rede.
- Compra direta na Cakto sem conta no Kordena (provisionar conta pela compra).
- Expiração por tempo de assinatura ACTIVE sem renovação recebida.

## Testes
- `tests/unit/comercial/test_cakto_kordena_billing.py` (26): ofertas, link do
  checkout, assinatura HMAC/tempo/segredo, mapeamento de eventos, ordem.
- `tests/integration/comercial/test_cakto_kordena_fluxo.py` (7): pipeline real
  KCA-10 + Subscription Engine + catálogo: ativação, reenvio idempotente,
  renovação antecipada, atraso → renovação, reembolso, cancelamento, compra de
  outro plano/e-mail sem efeito, assinatura forjada rejeitada.

## Rollback
Reverter o commit. Sem migration; nenhum dado novo além de inbox/bindings que
o pipeline KCA-10 já mantém. Sem a conta provider CAKTO ativa, o adapter não
recebe nada.

## Gate
Merge e deploy só com o sim do Fábio. Ativação em produção exige, nesta ordem:
conta provider CAKTO (DRAFT) → webhook criado na Cakto apontando para
`/v1/commercial/billing/webhooks/<provider_account_id>` com os 10 eventos e os
8 produtos → segredo do webhook cadastrado na conta → teste de conexão →
ACTIVE → rota KORDENA (pix/cartão) → compra real de teste com reembolso.
