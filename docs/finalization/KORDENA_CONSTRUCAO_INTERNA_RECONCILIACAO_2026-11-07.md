# Kordena — reconciliação da construção interna (07/11/2026)

**Autoridade:** `faabio3131/fm-ai-platform`, base `production@d5c3af116ff51d99d83b758dc0aecb1edbe2323d`. Ambiente produtivo: Contabo, com deploy automático ao alterar `production`.

## Decisão de engenharia
Construção de software, homologação externa e release são gates independentes. Construir até 100% internamente significa entregar código real, integração, persistência, testes de segurança e regressão; não depende de credenciais, contrato de parceiro ou teste financeiro real. Não marcar cadastro sem adapter como concluído. Merge em `production` dispara deploy e requer gate próprio.

## Entregas financeiras verificadas
- **PR #248** — Asaas Pix/cartão no PDV, ledger, Vault, webhooks, estorno e testes. Commit `688e7a109861974a1ba40ac72360cb737bdacb7a`: **10/10 workflows SUCCESS**. Aberta em Draft; não mergeada.
- **PR #249** — PicPay Pix, Pagar.me V5 Pix/cartão/estorno/webhooks, fábrica 99Food e manifesto governado. Commit `c910088aacc946fea28cbb919e2e56861f46c5c6`: **10/10 workflows SUCCESS** na base temporária `production` para certificar o conjunto. Aberta em Draft; depende da integração ordenada da #248.
- Testes locais adicionais: 152 aprovados na matriz de pagamentos/marketplaces; 23 aprovados após correção do catálogo; nenhum dinheiro real movimentado.
- A 99Food possui domínio de pedidos e transporte parametrizado Open Delivery com Vault, host allowlist e contrato verificado. **A especificação oficial privada ainda não foi recebida**: endpoints, método de autenticação e schema reais não podem ser inventados. Não declarar integração oficial homologada nem universalmente compatível.

## Recuperação seletiva de PRs históricas — branch de construção
Branch `fix/kordena-internal-backlog-20261107`, criada de `production`, sem alteração no worktree original do proprietário:
- PR #207: diagnóstico HTTP 503 sanitizado do Gerente IA e teste que impede vazamento de mensagem/segredo. Commit `2a997c6`; teste específico aprovado.
- PR #217: histórico de homologação da Atendente restaurável por 30 minutos, isolado por operador/tenant/unidade, com mensagem inicial preservada. Commit `d6ba7ae`; frontend aguardando certificação completa.
- PR #200: feedback de gravação de voz, transcrição Gemini preservada quando há capability textual explícita, e migration **nova `0071_platform_gemini_reconciliation_v1`** (a versão `0069` já pertence a Delivery em `production`). Commit `fe985a5`; 6 testes Python, 2 Node e manifest de migration aprovados; CI/frontend ainda são gates de fechamento.
- PR #199: responsividade do botão de voz **ainda não estava em `production`**; o delta útil foi portado para esta branch junto à recuperação de voz da #200, preservando botões de largura total no mobile. Pendente integração canônica.
- PR #229: política de separação de gates e inventário histórico AI FinOps recuperados para documentação atualizada.

## PRs históricas — classificação atual
- #202: **encerrada sem merge**, obsoleta por depender exclusivamente da homologação Render.
- #228: **encerrada sem merge**, referência histórica Railway/staging de 17/10, substituída pelo CURRENT Contabo.
- #224: atribuição de SQL do checkout; avaliar integração do diagnóstico em `production` sem reintroduzir dependências Railway.
- #203: infraestrutura Render com outros deltas de UI; requer análise seletiva antes de encerrar, sem merge cego.
- #199, #200, #207, #217 e #229: encerrar somente após incorporar e certificar os deltas úteis na linha canônica. Não descartar histórico prematuramente.

## Pendências internas que NÃO podem ser confundidas com configuração externa
- Revisar se todos os provedores financeiros ofertados no cadastro têm runtime real; `efi`, Cielo, Stone, Rede, Getnet e outros permanecem marcados como não operacionais no catálogo, portanto **cadastro não equivale a integração de cobrança**.
- Certificar branch de recuperação (frontend, migrations fresh/upgrade, regressão, CI), e revisar rotas de IA/AI FinOps à luz da migration `0070_ai_franchise_budget_v1`. O inventário de 18/10 é histórico e não prova pendências atuais.
- Reconciliar e classificar PRs antigas sem merge cego de `staging` em `production`.

## Dependências exclusivamente externas posteriores
Credenciais/contas oficiais de Asaas, PicPay, Pagar.me, 99Food e demais provedores; homologação de transações, callbacks, estornos e contrato técnico de parceiro; certificados fiscais e ambientes de órgãos públicos; dados de clientes-piloto; autorização operacional de deploy. Nenhuma dessas provas foi fabricada.

**Estado:** construção interna em avanço, não é declaração de 100% global da V1. `production` não foi alterada nesta frente. Próximo gate: certificar CI do backlog e fechar os adapters internos ainda não operacionais antes de propor release.
