# Kordena × Cakto — integração de assinaturas (design, 14/12/2026)

## Objetivo
Uma compra paga na Cakto de qualquer uma das 8 ofertas do Kordena (4 planos ×
mensal/anual) ativa o plano certo no Kordena. Renovação estende o período,
atraso marca a assinatura em atraso, cancelamento mantém o acesso até o fim do
ciclo pago, e reembolso ou chargeback desligam o acesso na hora.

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
A venda acontece na Cakto e assim continua (decisão do Fábio, 14/12/2026): os
botões do site levam direto ao checkout. Há dois caminhos, e os dois terminam
no mesmo pipeline KCA-10.

### Compra direta no link da Cakto (caminho principal)
1. O cliente paga na Cakto sem ter conta no Kordena.
2. O webhook `purchase_approved` chega sem vínculo. Em vez de ir para a fila de
   revisão, o pipeline pede ao adapter os dados do comprador
   (`BillingPurchaseClaimProvider.extract_purchase_claim`, contrato em
   `core/comercial/billing.py`) e chama `AplicacaoCompraExternaV1`
   (`application/commercial_external_purchase.py`):
   - e-mail com acesso Kordena → usa essa conta;
   - e-mail sem acesso → cria a conta pela saga de provisioning (KCA-05), com
     chave `external-purchase:<referência>` (reenvio não duplica) e senha
     interna aleatória que nunca sai do servidor;
   - abre a assinatura `PENDING` no plano comprado e grava o vínculo;
   - a ativação segue pelo evento canônico, como em qualquer compra.
3. Quem não tinha identidade recebe o e-mail "Seu acesso ao Kordena está
   pronto" com link de uso único para criar a senha (mesmo token da
   recuperação de senha, validade de 2 horas, o teto de segurança). Depois
   disso, "Esqueci minha senha" com o e-mail da compra resolve. Quem já tinha
   identidade de outro produto F&M entra com a senha de sempre.
4. Falha no envio do e-mail não desfaz a compra: fica auditada
   (`commercial.external_purchase.access_email_failed`).

Só a compra aprovada abre conta. Renovação, atraso ou cancelamento sem
vínculo seguem para retry e dead letter. Segunda compra de um e-mail cujo
plano está ativo ou cancelado (troca de plano, recompra) vai para dead letter
para tratamento manual, sem mexer na assinatura atual.

O reprocessamento pela administração (`process-retries`, replay de dead
letter) usa o mesmo caminho; para isso o router administrativo passou a
receber o registro de providers e o disparador de e-mail do app.

### Compra a partir do app
1. Conta já existente (cadastro público + teste, KCA-06/07).
2. No app escolhe o plano → `POST /v1/commercial/access/checkout` cria a
   assinatura `PENDING` e o adapter devolve o link da oferta com `email` e
   `sck` preenchidos.
3. O webhook encontra o vínculo e ativa.

### Pendência legal
Conta criada pela compra ainda não registra aceite de termos e privacidade.
O aceite no primeiro acesso entra no trabalho de adequação legal (LGPD,
termos, reembolso) que o Fábio pediu em 14/12.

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
| `subscription_canceled` | `subscription_canceled` + `cancel_at_period_end` | acesso até o fim do ciclo |
| `refund`, `chargeback` | `subscription_canceled` | cancela na hora |

Outros eventos (`purchase_refused`, `pix_gerado`...) não devem ser assinados no
painel da Cakto; se chegarem, vão para dead letter sem efeito.

Ordem: `provider_sequence = milissegundos × 10 + prioridade`, para que uma
renovação nunca seja descartada como fora de ordem por uma compra no mesmo
instante e um reembolso sempre vença a compra que estorna.

## Fim do ciclo e folga de renovação
- Cancelamento pedido pelo cliente agenda o fim (`agendar_cancelamento_fim_periodo`):
  a assinatura segue ACTIVE com `cancel_at_period_end`, e o entitlement, que
  vale até `current_period_end`, bloqueia sozinho 5 minutos depois do fim
  (tolerância já existente). Nada depende de rotina agendada. Se o período já
  venceu ou a assinatura não está ACTIVE, cancela na hora.
- Reembolso e chargeback continuam cancelando na hora, inclusive depois de um
  cancelamento agendado.
- O primeiro período ganha 1 dia de folga (`TOLERANCIA_RENOVACAO_DIAS`) para a
  renovação da Cakto chegar sem bloquear o cliente por algumas horas. A
  renovação encadeia do fim vigente, então a folga não acumula.
- O registro da assinatura continua ACTIVE com o cancelamento marcado depois
  do fim; o acesso já está bloqueado. Fechar o status como CANCELED fica para
  uma rotina de limpeza futura.

## Mudança provider-neutral no KCA-10
- `AplicacaoBillingEventsV1` aceita um `external_purchase` opcional; sem ele o
  comportamento antigo (compra sem vínculo → dead letter) continua igual.
- `subscription_canceled` com `cancel_at_period_end` nos metadados agenda o
  fim do ciclo.

`_apply_subscription_event` para `subscription_renewed`:
- se a assinatura estiver PAST_DUE ou SUSPENDED, reativa antes de renovar
  (renovação paga encerra o atraso);
- se o pagamento chegou antes do fim do período, o novo período começa no fim
  do atual e mantém a duração paga (antes falhava por sobreposição e a
  assinatura ficaria sem renovar).

## Fora do escopo desta entrega
- Configuração em produção (conta provider CAKTO, rota de cobrança, webhook no
  painel da Cakto, segredo): depende do sim do Fábio. **Atualização 19/12/2026:**
  feita em 15/12/2026 e comprovada com compra e reembolso reais; ver
  `docs/finalization/KORDENA_CAKTO_PRODUCAO_EVIDENCIA_2026-12-19.md`.
- Troca de plano: a Cakto exige nova compra e cancelamento da antiga; fica em
  dead letter para tratamento manual.
- Unidade extra do plano Rede.
- Aceite de termos no primeiro acesso (trabalho legal à parte). **Atualização
  19/12/2026:** entregue na #271 e ligado em produção.

## Testes
- `tests/unit/comercial/test_cakto_kordena_billing.py` (30): ofertas, link do
  checkout, assinatura HMAC/tempo/segredo, mapeamento de eventos, ordem, folga
  do primeiro período, cancelamento no fim do ciclo, dados do comprador.
- `tests/integration/comercial/test_cakto_kordena_fluxo.py` (13): pipeline real
  KCA-10 + Subscription Engine + catálogo + provisioning: ativação, reenvio
  idempotente, renovação antecipada, atraso → renovação, reembolso,
  cancelamento com acesso até o fim do ciclo e bloqueio depois, compra direta
  sem conta (cria conta, ativa, manda acesso uma vez), renovação e cancelamento
  da compra direta, segunda compra em revisão, falha de e-mail sem desfazer a
  compra, renovação sem vínculo sem criar conta, assinatura forjada rejeitada.

## Rollback
Reverter os commits. Sem migration; nenhum dado novo além de inbox/bindings que
o pipeline KCA-10 já mantém. Sem a conta provider CAKTO ativa, o adapter não
recebe nada.

## Gate
Merge e deploy só com o sim do Fábio. Ativação em produção exige, nesta ordem:
conta provider CAKTO (DRAFT) → webhook criado na Cakto apontando para
`/v1/commercial/billing/webhooks/<provider_account_id>` com os 10 eventos e os
8 produtos → segredo do webhook cadastrado na conta → teste de conexão →
ACTIVE → rota KORDENA (pix/cartão) → compra real de teste com reembolso.
