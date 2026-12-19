# KORDENA — CRONOGRAMA MESTRE DE FINALIZAÇÃO V1 COMERCIAL

**Versão:** 2.0 — Final Reconciliada
**Data-base:** 30/09/2026
**Empresa:** Nova FM Tecnologia
**Produto:** Kordena
**Escopo:** conclusão integral do Kordena V1 para operação comercial controlada.
**Exclusão deliberada:** integração/cutover Kordena → NFCore. Essa integração será executada posteriormente em cronograma próprio.

---

## 1. ORDEM EXECUTIVA

A execução seguirá continuamente:

```text
CONFIRMAR CURRENT
→ EXECUTAR
→ CORRIGIR
→ TESTAR
→ AUDITAR
→ CERTIFICAR
→ MERGEAR QUANDO APLICÁVEL
→ VALIDAR PÓS-MERGE
→ ATUALIZAR CURRENT
→ PRÓXIMO BLOCO
```

Não solicitar autorização a cada PR/bloco. Interromper somente em STOP condition real ou em ação que dependa de decisão humana/externa obrigatória, como autorização de release público, contratação/ativação de provider, KYC, credencial real, mudança destrutiva, operação financeira real ou alteração crítica de produção.

Nenhum bloco pode ser marcado PASS somente porque o código existe ou a CI está verde. Quando a fase exigir runtime real, provider real, integração real, staging real, produção real ou evidência externa, essa evidência deve existir.

---

## 2. AUTORIDADE DE CONTINUIDADE — CURRENT CERTIFICADO EM 01/11/2026

> **Esta seção substitui operacionalmente o snapshot datado de 30/09/2026.** O restante do documento é mantido como plano e histórico, não como afirmação de que todos os gates de lançamento público foram concluídos. Reconciliação e evidências completas: [KORDENA_CURRENT_PRODUCAO_2026-11-01.md](KORDENA_CURRENT_PRODUCAO_2026-11-01.md).

```text
PROJECT = Kordena V1
REPOSITORY = faabio3131/fm-ai-platform
PRODUCTION_BRANCH = production
PRODUCTION_DEPLOYED_SHA = 53013ae44449936a383517211a7d21b53932b2fd
PRODUCTION_RELEASE_PR = #235 MERGED
FUNCTIONAL_IMPLEMENTATION_PR = #234 MERGED (staging/kordena-premium)
STAGING_SNAPSHOT_2026_11_01 = ebf8cdb9420d3b36af59d19f3281d95cbb4746ba
PRODUCTION_PREVIOUS_SHA = 6808a0352fc8de298762bd1316503b3a0e135720
HOSTING = CONTABO vmi3692211 / 13.140.234.22
DEPLOY = cron */5 * * * * -> /opt/fm/kordena/deploy.sh
DEPLOY_STATE = PASS (2026-11-01T21:26:45Z == DEPLOY OK 53013ae)
FRONTEND = https://app.kordenaia.com.br (HTTP 200)
API = https://api.kordenaia.com.br/healthz (HTTP 200)
POSTGRESQL = healthy / database_ready
BACKUP_PREDEPLOY = VERIFIED SHA256
UPSELL_CROSS_SELL_CODE = IMPLEMENTED + TESTED + DEPLOYED
UPSELL_CROSS_SELL_EXTERNAL_WHATSAPP_HOMOLOGATION = PENDING_EXTERNAL_EVIDENCE
PUBLIC_SIGNUP_TRIAL_AND_COMMERCIAL_GO = NOT IMPLIED BY THIS DEPLOY
NFCORE_CUTOVER = OUT_OF_SCOPE
```

**Governança de promoção:** `production` é a fonte do deploy, `staging/kordena-premium` **não**. Em 01/11, as histórias eram divergentes (production com 1.151 commits exclusivos). A promoção correta foi cherry-pick seletivo dos quatro commits de #234 sobre production, PR #235, nove checks CI SUCCESS e merge SHA protegido. **Não dar merge direto de staging para production nem reconstruir a Evolution preservada.** Qualquer merge em `production`, inclusive apenas documentação, aciona o cron e exige a governança de deploy.

**Estado final deste trabalho específico:** upsell/cross-sell da Atendente IA no fluxo WhatsApp Evolution **PASS técnico/deploy**; homologação externa por conversa real **PENDENTE**. Preservar explicitamente essa pendência, inclusive aceite/recusa, carrinho, checkout e não duplicidade; não anunciar certificação real sem prova.

**Atenção aos registros históricos:** todas as referências abaixo a Railway/Vercel, MAIN_PROMOTION e staging como ambiente implantado são snapshots/documentos anteriores e devem ser verificadas novamente antes de executar. `KORDENA_V1_COMMERCIAL_READY=TRUE` é uma definição de objetivo, não um estado declarado em 01/11.

---

## 3. ESTADO JÁ CONCLUÍDO — NÃO REFAZER

### 3.1 Linha comercial KCA

```text
KCA-00 → KCA-16 = PASS
KCA-17 technical readiness = PASS / MERGED
KCA-G17 public release = BLOCKED_EXTERNALLY
```

O KCA-16 já comprovou em staging efêmero a jornada comercial completa com sandbox, incluindo signup, verificação, tenant/unidade, trial, entitlement, login, operação, expiração, paywall, checkout sandbox, webhook, reconciliation, subscription ACTIVE, restauração de acesso, atualização do FMCC e observabilidade.

O KCA-17 já comprovou readiness técnico, backup/restore isolado, schema, health, secret scan, regressão integral, segurança e rollback técnico.

Portanto: **não reconstruir KCA-00→17.** As fases deste cronograma são fechamento de release sobre o CURRENT atual e resolução dos bloqueios externos restantes.

### 3.2 Web Parity / funcionalidades

Os 33 Work Packages funcionais da V1 estão certificados internamente. Não reabrir funcionalidade certificada sem regressão objetiva no CURRENT.

### 3.2.1 WP-017 — Marketing / Campanhas — escopo V1 congelado

```text
WP-017 V1 = CERTIFIED
ESCOPO = CAMPANHAS ORGÂNICAS/DIRETAS
MÍDIA PAGA = OUT_OF_SCOPE
PENDÊNCIA V1 = NENHUMA
```

Para a V1 comercial, campanhas significam ações sem compra de mídia, baseadas em CRM/base própria, consentimento e canais efetivamente suportados. O canal externo comprovado no CURRENT certificado é o WhatsApp comercial.

Meta Ads, Instagram Ads, Google Ads, orçamento de mídia, bidding, CPC/CPM/CPA/ROAS, conjuntos de anúncios e gestão de tráfego pago **não são requisitos da V1** e não podem ser reclassificados como gap, bloqueio ou pendência do WP-017.

Referência normativa: `docs/web-parity/WP017_V1_ORGANIC_CAMPAIGNS_SCOPE_DECISION.md`.

### 3.3 Gemini e Google Maps

```text
Gemini platform_managed = HOMOLOGADO
Google Maps platform_managed = HOMOLOGADO
Platform Integration Control = IMPLEMENTADO
```

Regras absolutas:

- não configurar Gemini novamente;
- não homologar Gemini novamente;
- não configurar Maps novamente;
- não homologar Maps novamente;
- uso de Gemini/Maps em teste E2E é somente regressão de consumo de serviço já homologado;
- somente reabrir a integração se surgir regressão técnica objetiva.

### 3.4 Visual Premium

```text
Visual Premium Kordena = IMPLEMENTADO
```

Não executar redesign global. O que resta é QA visual final e correções cirúrgicas.

### 3.5 FM Command

```text
FUNCIONAL = DONE
F20 = DONE
F21 = DONE
PRE-PREMIUM = CERTIFIED
```

Não reconstruir o Command. Para o Kordena, falta somente fechar o runtime real Kordena ↔ Command e provar health/sync/provenance.

---

## 4. ESCOPO DESTA FINALIZAÇÃO

Este cronograma deve fechar tudo que seja necessário para declarar:

```text
KORDENA_V1_COMMERCIAL_READY = TRUE
```

Inclui:

- fechamento do CURRENT;
- regressão do delta posterior ao KCA-17;
- Gerente IA em jornada real governada;
- Kordena ↔ FM Command runtime live;
- billing SaaS de produção;
- e-mail transacional de produção;
- Termos/Privacidade/LGPD aplicáveis;
- suporte operacional;
- domínio/DNS/TLS/bindings;
- secrets/runtime config;
- observabilidade e alertas;
- backup/restore/rollback de release;
- Fiscal V1 no escopo de lançamento realmente suportado;
- integrações tenant-managed anunciadas no lançamento;
- segurança/RBAC/tenancy/dados;
- QA Visual Premium;
- E2E comercial final;
- release candidate;
- promoção staging → main;
- deploy do SHA certificado;
- release público controlado;
- estabilização e certificação final.

---

## 5. ÚNICA EXCLUSÃO DELIBERADA — NFCORE

Durante todo este cronograma é proibido iniciar:

```text
KordenaFiscalContractPack
FM Fiscal Bridge
NFCore client
NFCore cutover
dual-read
shadow traffic
NFCore migration rehearsal
writer freeze para NFCore
NFCore production activation
```

O Kordena será finalizado utilizando o Fiscal V1 atual.

Somente depois de:

```text
KORDENA V1 FINALIZADO
+
NFCORE FINALIZADO
+
NFCORE HOMOLOGADO EXTERNAMENTE
```

será aberto um novo projeto:

```text
CRONOGRAMA MESTRE — KORDENA → NFCORE CUTOVER
```

---

# 6. KF-00 — CURRENT FREEZE + RECONCILIAÇÃO FINAL

## Objetivo

Criar a baseline exata da release final e eliminar qualquer pendência falsa herdada de documentos históricos.

## Executar

1. confirmar `staging/kordena-premium@57bbf18...`;
2. confirmar `main@5a17b0c...`;
3. confirmar relação `ahead=896 / behind=0` ou registrar novo CURRENT se tiver mudado;
4. confirmar zero PR aberta inesperada;
5. confirmar deployment Railway do Kordena;
6. confirmar PostgreSQL saudável;
7. conferir migrations e schema atual;
8. conferir workflows obrigatórios;
9. conferir KCA Execution Tracker;
10. conferir State Ledger Web Parity;
11. confirmar KCA-00→16 PASS;
12. confirmar KCA-17 technical PASS;
13. confirmar Gemini HOMOLOGADO;
14. confirmar Maps HOMOLOGADO;
15. confirmar Visual Premium implementado;
16. confirmar ausência de NFCore no runtime Kordena;
17. listar apenas gaps de release ainda não provados.

## Proibido

- transformar histórico em pendência;
- reabrir Gemini/Maps;
- refazer KCA;
- iniciar redesign;
- iniciar NFCore.

## Gate KF-G00

```text
CURRENT_CONFIRMED
NO_PROJECT_DRIFT
NO_FALSE_PENDING_ITEMS
NO_UNEXPECTED_NFCORE_COUPLING
RELEASE_BASELINE_FROZEN
```

---

# 7. KF-01 — AUDITORIA DO DELTA PÓS-KCA-17

## Objetivo

O KCA-17 técnico foi certificado antes das últimas mudanças da branch. Auditar somente o delta posterior ao candidate KCA-17 até o HEAD atual, sem refazer o projeto inteiro.

## Foco obrigatório

- centralização `platform_managed` de Gemini/Maps;
- Control Plane do Command;
- mudanças de integração;
- correções de escopo operacional tenant/unidade;
- mappings de unidade → loja legada;
- compactação visual/workspaces;
- Gerente IA;
- rotas administrativas afetadas;
- qualquer migration pós-KCA17;
- qualquer alteração de auth/RBAC/step-up;
- qualquer alteração em billing/comercial/fiscal.

## Executar

- diff audit;
- targeted tests por área tocada;
- migration/schema validation;
- secret scan;
- dependency audit proporcional;
- regressão dos contratos afetados;
- confirmar que Gemini/Maps continuam HOMOLOGADOS e consumíveis pelo runtime atual sem nova homologação.

## Gate KF-G01

```text
POST_KCA17_DELTA_AUDITED
ZERO_UNEXPLAINED_CHANGE
ZERO_CRITICAL_REGRESSION
```

---

# 8. KF-02 — GERENTE IA / CORE — RELEASE E2E NO CURRENT

## Objetivo

Validar o Gerente IA no HEAD atual, reutilizando Gemini/Maps já homologados.

## Jornada

```text
usuário autorizado
→ Kordena
→ tenant/unidade server-side
→ Gerente IA
→ contexto governado
→ Gemini já homologado
→ ferramentas permitidas
→ dados canônicos
→ Maps já homologado quando necessário
→ resposta
→ provenance/correlation/audit
```

## Gate KF-G02

```text
GERENTE_IA_RELEASE_E2E_GREEN
ZERO_CROSS_TENANT
ZERO_AUTH_BYPASS
ZERO_SECRET_EXPOSURE
```

---

# 9. KF-03 — KORDENA ↔ FM COMMAND RUNTIME LIVE

## Objetivo

Fechar o bloqueio `fmcc_operational_runtime` sem reconstruir o Command.

## Arquitetura

```text
FM COMMAND
→ connector server-to-server
→ /v1/control-plane/fmcc
→ autoridades canônicas Kordena
```

Nunca:

```text
Command → SQL direto → banco Kordena
```

## Gate KF-G03

```text
KORDENA_COMMAND_RUNTIME_CONNECTED
HEALTH_PASS
SYNC_PASS
PROVENANCE_PASS
NO_DIRECT_DB_ACCESS
```

---

# 10. KF-04 — BLOQUEADORES COMERCIAIS EXTERNOS OBRIGATÓRIOS

Fechar com evidência real: billing SaaS de produção, e-mail transacional, Termos/Privacidade/LGPD, suporte operacional e baseline de clientes externos.

Nenhuma cobrança real deve ocorrer sem autorização explícita para o teste financeiro real.

## Gate KF-G04

```text
BILLING_PRODUCTION_READY
TRANSACTIONAL_EMAIL_READY
LEGAL_TERMS_READY
SUPPORT_READY
LIVE_CUSTOMER_BASELINE_KNOWN
```

---

# 11. KF-05 — DOMÍNIO + RUNTIME DE PRODUÇÃO + CONFIGURAÇÃO SEGURA

Domínio oficial: `kordenaia.com.br`.

Certificar DNS, HTTPS/TLS, bindings, CORS/cookies/callbacks, health/readiness, deploy identity, secrets, banco, migrations, backups, observabilidade e logs sanitizados.

## Gate KF-G05

```text
DOMAIN_DNS_TLS_PASS
PRODUCTION_RUNTIME_CONFIG_PASS
SECRETS_PASS
HEALTH_READY_PASS
```

---

# 12. KF-06 — FISCAL V1 + INTEGRAÇÕES DE LANÇAMENTO

NFCore está fora. Para Fiscal V1 e integrações tenant-managed, anunciar somente o que possuir evidência real; o restante permanece sandbox-only, configurável ou desabilitado/não anunciado.

Gemini e Maps já estão HOMOLOGADOS; apenas smoke de regressão quando necessário.

## Gate KF-G06

```text
FISCAL_V1_LAUNCH_SCOPE_TRUTHFUL
NO_FAKE_PROVIDER_HOMOLOGATION
ALL_ADVERTISED_INTEGRATIONS_EVIDENCED_OR_DISABLED
```

---

# 13. KF-07 — REGRESSÃO FUNCIONAL + SECURITY / TENANCY / DATA FINAL

Executar regressão funcional integral, RBAC, adversarial, migrations/schema, Ruff, mypy, Python, Node, ESLint, TypeScript, build, Playwright, accessibility, responsiveness, secret scan e dependency audit.

## Gate KF-G07

```text
FULL_RELEASE_REGRESSION_GREEN
BLOCKER = 0
CRITICAL = 0
HIGH = 0
MEDIUM_BLOCKING = 0
CROSS_TENANT = 0
SECRET_LEAK = 0
```

---

# 14. KF-08 — VISUAL PREMIUM FINAL QA

Não é redesign. Revisar todas as telas, controles clicáveis, responsividade e acessibilidade, sem alterar contratos/autoridades.

## Gate KF-G08

```text
PREMIUM_UI_FINAL_QA_PASS
ZERO_DEAD_CONTROLS
ZERO_FUNCTIONAL_REGRESSION
```

---

# 15. KF-09 — MASTER COMMERCIAL E2E FINAL

Executar no release environment, ainda com signup público fechado, a jornada completa de novo cliente até subscription ACTIVE/restauração de acesso/Command atualizado, sem SQL ou correção manual de dados.

Quando não houver autorização para dinheiro real, usar sandbox controlado até o limite permitido e manter o gate financeiro pendente; nunca fingir pagamento real.

## Gate KF-G09

```text
MASTER_COMMERCIAL_E2E_PASS
NO_MANUAL_DATA_FIX
NO_AUTHORITY_BYPASS
```

---

# 16. KF-10 — PRODUCTION RELEASE CANDIDATE

Pré-condição: KF-G00 → KF-G09 verdes.

Produzir candidate SHA imutável, manifests, relatórios, evidências E2E/runtime/billing/e-mail/Command/Fiscal, backup/restore, rollback e incident runbook. Public signup continua OFF.

## Gate KF-G10

```text
PRODUCTION_CANDIDATE_CERTIFIED
```

---

# 17. KF-11 — PROMOÇÃO `staging/kordena-premium` → `main`

Executar freeze, ancestry/diff, revisão de migrations/workflows, scans/audits/regressões/E2E/security/build/backup/rollback, PR formal, CI exact-head, auditoria, merge sem reescrever história, CI pós-merge e comprovação de deployment do SHA certificado.

## Gate KF-G11

```text
MAIN = CERTIFIED_KORDENA_RELEASE_SHA
DEPLOYMENT_SHA = MAIN_CERTIFIED_SHA
```

---

# 18. KF-12 — RELEASE PÚBLICO CONTROLADO

Somente após autorização humana explícita de release.

Ativar `PUBLIC_SIGNUP OFF → ON`, executar canary e manter kill switch para novos signups/trials.

## Gate KF-G12

```text
CONTROLLED_RELEASE_GREEN
```

---

# 19. KF-13 — ESTABILIZAÇÃO + CERTIFICAÇÃO FINAL

Observar incidentes, signup/provisioning/auth/trial/billing/webhook/entitlement/AI/Maps/Command/Fiscal/DB/retries/suporte/custo e reexecutar jornada real controlada.

Somente declarar `KORDENA_V1_COMMERCIAL_READY = TRUE` quando todos os gates aplicáveis estiverem PASS, produção estiver no SHA certificado, nenhum blocker/critical/high/cross-tenant/secret leak estiver aberto, integrações anunciadas possuírem evidência e NFCore continuar fora do runtime.

---

# 20. MATRIZ DE STATUS INICIAL DESTE CRONOGRAMA

| Área | Estado inicial | Ação |
|---|---|---|
| KCA-00→KCA-16 | PASS | preservar |
| KCA-17 técnico | PASS / MERGED | preservar |
| KCA-G17 release público | BLOCKED_EXTERNALLY | fechar neste cronograma |
| Gemini | HOMOLOGADO | não refazer |
| Google Maps | HOMOLOGADO | não refazer |
| Platform Integration Control | IMPLEMENTADO | validar regressão |
| Gerente IA | certificado historicamente | smoke/E2E release no current |
| Visual Premium | IMPLEMENTADO | QA final |
| Railway Kordena | SUCCESS | reconciliar release role/SHA |
| PostgreSQL | SUCCESS | backup/restore/release evidence |
| Command funcional | DONE | conectar runtime live |
| Billing SaaS produção | LIGADO_EM_PRODUÇÃO (Cakto, 15/12/2026) | compra e reembolso reais processados; criação de conta/link de acesso e 3 eventos antigos pendentes (ver seção de 19/12/2026) |
| E-mail transacional produção | PENDING_EVIDENCE | obrigatório |
| Termos/Privacidade | PUBLICADO + ACEITE LIGADO (16/12/2026) | termos 1.2 com dados da FM TECNOLOGIA IA LTDA (#274); revisão por advogado dispensada pelo Fábio em 19/12/2026 |
| Suporte | PENDING_EVIDENCE | obrigatório |
| DNS/TLS/app binding | PENDING_EVIDENCE | obrigatório |
| Cliente externo existente | PENDING_EVIDENCE | auditar runtime |
| Fiscal V1 launch scope | certificação interna | definir/provar escopo externo anunciado |
| Integrações tenant-managed | certificação varia | provar ou desabilitar/não anunciar |
| Public release authorization | DEFERRED | decisão humana final |
| NFCore integration | DEFERRED_BY_DESIGN | cronograma futuro |

---

# 21. EVIDÊNCIA OBRIGATÓRIA POR BLOCO

Nenhum bloco fecha sem registrar PROJECT, REPOSITORY, BRANCH, HEAD_INICIAL, HEAD_FINAL, PR, FILES_CHANGED, MIGRATIONS, SCHEMA, TESTS, PASS, FAIL, SKIP, CI_RUNS, SECURITY_RESULT, SECRET_SCAN, DEPENDENCY_AUDIT, DEPLOYMENT_SHA, DATABASE_STATUS, EXTERNAL_EVIDENCE, KNOWN_LIMITATIONS, ROLLBACK e GATE. Itens não aplicáveis devem ser `N/A + motivo`.

---

# 22. STOP CONDITIONS GLOBAIS

Interromper progressão e corrigir a causa em caso de cross-tenant/cross-unit, secret leak, auth/RBAC/step-up bypass, corrupção/perda de dados, duplicidade comercial, migration destrutiva não governada, SHA errado deployado, CI crítico vermelho, HIGH/CRITICAL aberto, provider/cobrança real não autorizado, webhook sem verificação, documentação divergente do CURRENT, acesso SQL direto Command→Kordena, fake homologation, feature anunciada sem evidência, NFCore prematuro, LLM mutacional sem gate humano/determinístico ou ausência de backup/rollback.

---

# 23. DEFINIÇÃO DE PRONTO — KORDENA V1

```text
FUNCTIONAL = PASS
COMMERCIAL = PASS
SECURITY = PASS
TENANCY = PASS
RBAC = PASS
DATA = PASS
GERENTE_IA = PASS
GEMINI = HOMOLOGATED
MAPS = HOMOLOGATED
COMMAND_RUNTIME = PASS
BILLING = PASS
TRANSACTIONAL_EMAIL = PASS
LEGAL = PASS
SUPPORT = PASS
DOMAIN_TLS = PASS
FISCAL_V1_LAUNCH_SCOPE = PASS/EXPLICITLY_LIMITED
ADVERTISED_INTEGRATIONS = PASS/EXPLICITLY_DISABLED
VISUAL_PREMIUM_QA = PASS
BACKUP_RESTORE_ROLLBACK = PASS
MASTER_COMMERCIAL_E2E = PASS
MAIN_PROMOTION = PASS
CONTROLLED_RELEASE = PASS
STABILIZATION = PASS
NFCORE_INTEGRATION = DEFERRED_BY_DESIGN
```

Resultado final:

```text
KORDENA_V1_COMMERCIAL_READY = TRUE
```

---

# 24. PRÓXIMO PROJETO APÓS O FECHAMENTO

Depois de o Kordena V1 estar comercialmente pronto e o NFCore estar finalizado/homologado, abrir `CRONOGRAMA MESTRE — KORDENA → NFCORE CUTOVER`. Nada disso pertence ao cronograma atual.

---

## Atendente WhatsApp — endereço por CEP + número (16/12/2026)

- Base: `production@5ee8dd60636c487bda2b764486f2572a2e8568a0`; branch `fix/atendente-endereco-cep-numero`.
- Ao escolher entrega, a atendente pede CEP e número do imóvel, juntos ou em mensagens separadas; número puro nessa etapa é o imóvel, não opção do cardápio.
- A consulta usa o Google Maps gerenciado pela FM (escopo de plataforma do Command). Só sugere endereço quando há um único candidato completo, com CEP e número exatos, sem `partial_match` e com `location_type=ROOFTOP`.
- A sugestão é apresentada para confirmação explícita (“Sim, confirmar” / “Não, corrigir”, aceitando respostas naturais). Cotação de taxa/prazo e salvamento como endereço validado só acontecem depois do aceite.
- Resultado parcial, aproximado, ambíguo, divergente ou Maps indisponível falha fechado: não adivinha, não cota e pede só o dado que falta. A consulta postal de ajuda envia somente o CEP; a rua retornada nunca é prova do imóvel e só monta nova consulta ao Maps.
- Recusa/correção descarta a sugestão anterior e reaproveita apenas CEP/número ainda válidos. “Sim” genérico fora da etapa de confirmação não confirma sugestão antiga nem endereço salvo de outra etapa. Sugestão é isolada por tenant/unidade.
- Link do cardápio ficou fora desta mudança, para revisão separada.
- Cotação vinculada ao `place_id` exato confirmado: se a segunda consulta ao Maps devolver outro imóvel com o mesmo CEP/número, a rota não é calculada; o novo endereço é apresentado e exige novo aceite. “Sim” citando a mensagem da proposta anterior não confirma proposta corrigida; ids Evolution normalizados (`evo:`) no envio e na citação, em texto e áudio.
- Retorno tardio do provedor não regride estado: envio guarda conversa, mensagem de entrada, proposta e versão do estado; sucesso/erro só grava (id da proposta ou reenvio pendente) se essa origem ainda for a vigente, com verificação e gravação na mesma operação (CAS pela versão). Estado avançado registra só auditoria, sem regravar carrinho/proposta/metadados recentes nem deixar proposta antiga pendente.
- Cotação pós-confirmação usa número estruturado confirmado + `place_id`, sem reler o número da string formatada do Maps (formato BR "Rua X, 123 - Bairro, ..." derrubava a confirmação). Consulta só com a rua inclui o número já coletado.
- Gate offline executado com dados fictícios: `tests/unit/assistente_atendimento/` + Evolution = **197 passed**; fitness comercial da atendente = **14 passed**; Ruff nos arquivos da mudança = limpo.
- **Pendente de prova real controlada** após merge/deploy autorizados, em número dedicado/tenant autorizado: CEP+número juntos e separados, confirmação, recusa/correção, taxa/prazo, pagamento na entrega, Central, aceite, KDS/ticket, expedição, entrega e caixa. Sem essa prova, não declarar homologação do fluxo.

## Atendente WhatsApp — CEP malformado não mascarado + log Maps (16/12/2026)

- Base: `production@8a5d73741d6662c1a2242b201f32154d3e928efc`; branch `fix/cep-malformado-log-maps`, sem merge/deploy.
- Na prova controlada pós-#290, CEP digitado com 7 dígitos foi ignorado em silêncio e valeu o CEP guardado de conversa anterior. Correção: tentativa de CEP malformada avisa o cliente e pede o CEP certo antes de consultar, tanto aguardando endereço quanto corrigindo a sugestão; CEP antigo é descartado, número/rua preservados. CEP válido divergente substitui o pendente.
- Consulta ao Maps passa a registrar log estruturado sem PII (`consulta_endereco_maps`): código, variante, fallback postal, candidatos com `location_type`/`partial_match`/`types`/presença de componentes/confere CEP-número e motivo do provedor sanitizado. É a evidência para decidir, depois, qualquer mudança no critério — que nesta PR continua único/exato/completo/sem partial/`ROOFTOP`.
- Gate offline e CI registrados na descrição da PR; prova real controlada segue pendente pós-merge/deploy autorizados.

## Atendente WhatsApp — estado de endereço poluído/loop (16/12/2026)

- Base: `production@479f4a6` (merge da PR #291); branch `fix/estado-endereco-loop`.
- Prova controlada mostrou estado antigo retomado horas depois e frase do cliente ("não sei o nome da rua, puxa pelo CEP") aceita como rua, gerando loop pedindo bairro e CEP válido sem reconsulta limpa.
- Correção: pedido em andamento parado há 2h+ expira e a próxima mensagem começa atendimento novo (checkout/pagamento online/handoff preservados nas regras próprias); frase meta sobre endereço nunca vira logradouro nem bairro; CEP válido limpa rua/bairro parciais guardados e reconsulta o Maps só com CEP+número; mesma consulta falhando 2x muda a pergunta e na 3ª escala para humano com contexto, sem loop.
- Critério Maps inalterado (único/exato/completo/sem partial/`ROOFTOP`); sem cotação antes de confirmação explícita. Gate/CI na descrição da PR; prova real controlada segue pendente pós-deploy.

## Cobrança Cakto → Kordena em produção (registro de 19/12/2026)

Conferência só de leitura feita em 19/12/2026 no código (`production@b3fe256c`) e no servidor de produção (consultas `SELECT` em transação somente leitura). Detalhe em `docs/finalization/KORDENA_CAKTO_PRODUCAO_EVIDENCIA_2026-12-19.md`.

- Ligado: conta provedora CAKTO ativa em `production`, teste de conexão `pass`, 2 regras de rota de cobrança, rota `POST /v1/commercial/billing/webhooks/{provider_account_id}` (`http_api/commercial_billing_webhooks.py:58`).
- Prova real de 15/12/2026: `purchase_approved` → `subscription_active` (processado 18h19 BRT) e `refund` + `subscription_canceled` → assinatura `canceled` (18h24 BRT). Assinatura de verificação HMAC válida em todos os eventos.
- Correção que destravou o processamento: #272 (`267c17d9`, detach da inbox antes do commit). Termos 1.2 com dados cadastrais: #274. Aceite jurídico (`FM_LEGAL_ACCEPTANCE_ENFORCEMENT`) ligado em produção.
- Revisão por advogado: dispensada pelo Fábio em 19/12/2026 (“não precisamos de advogado”).
- **Ainda não confirmado:** criação da conta e envio do link de acesso após a compra (`application/commercial_external_purchase.py:70`); a assinatura ativou, mas esse passo não foi verificado no servidor.
- **Pendente:** 3 eventos da primeira tentativa (15/12, 17h13–17h36 BRT) sem efeito: 2 `verified` não processados (`purchase_approved`, `pix_gerado`) e 1 `dead_letter` (`BillingValidationError`). Não reprocessar sem decisão do Fábio: podem reativar compra já reembolsada.
- Fora deste registro: botões de compra nos sites (aguardam decisão do Fábio). Nenhum merge/deploy feito por esta atualização.
