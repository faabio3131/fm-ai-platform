# Kordena — aplicação dos limites dos planos (14/12/2026)

## Contexto

Grade oficial aprovada pelo dono do produto e publicada no FM Command em 14/12/2026
(KORDENA_PLAN_A a D). Regra FM: todo plano tem todas as funções; o que muda é o
volume de uso. Volumes por plano:

| Plano | Unidades (`units.max`) | Usuários (`users.max`) | Atendimentos de IA/mês (`ai.attendances.monthly`) |
|---|---|---|---|
| Essencial | 1 | 3 | 500 |
| Profissional | 1 | 8 | 1.500 |
| Avançado | 1 | ilimitado (null) | 4.000 |
| Rede | 3 | ilimitado (null) | 10.000 |

Definição aprovada em 14/12/2026: 1 atendimento de IA = 1 cliente atendido numa
janela de 24 horas. Quando a cota do mês acaba, o Atendente passa a conversa para
uma pessoa (HANDOFF_HUMANO) sem chamar a IA. O dono recebe alerta em 80% e 100%.

## Autoridade / source of truth

- Volumes: Plataforma Comercial (FM Command) → snapshot de entitlement → projeção
  local `fm_kordena_entitlement_projection_v1`. O Kordena só lê a projeção; não
  cria cópia paralela de plano.
- Contagem de atendimentos de IA: nova autoridade local do Kordena
  (`fm_kordena_atendimentos_ia_v1`), por tenant, mês de início no fuso de
  São Paulo.
- O orçamento de custo de IA em USD (`ai.budget.*`, franquia/FinOps) continua
  separado: protege o custo interno, não é a cota vendida ao cliente.

## Contratos / boundaries

- `application/commercial_plan_limits.py`: `resolver_limite` e
  `exigir_capacidade_quantitativa`; erro `LimitePlanoExcedido`
  (capability_key, limite, em_uso, motivo).
- `AplicacaoAdministracaoProprietarioV1`: criar/reativar unidade e criar/reativar
  usuário verificam vaga antes de gravar. A criação do dono no signup
  (`commercial_provisioning`) não passa por essa verificação.
- HTTP: `/v1/admin/usuarios*` e `/v1/admin/unidades*` respondem 409
  `{"erro":"plano.limite_excedido","motivo","capability_key","limite","em_uso"}`.
- `application/kordena_cota_atendimento_ia.py`: `registrar_atendimento_ia`
  (decide e conta) e `uso_atendimentos_ia_mes` (leitura).
- Canal WhatsApp (`RuntimeCanalWhatsAppV1.processar_mensagem`): antes de chamar
  a IA para mensagem de texto ou áudio, registra o atendimento em transação
  própria; se negado, faz handoff humano sem chamar a IA. Conversas já em
  HANDOFF_HUMANO não contam.
- Leitura para o painel do dono: `GET /v1/admin/plano/uso-atendimentos-ia`
  (periodo, cota_aplicada, limite, em_uso, alertas).

## Tenant / unidade / RBAC / auditoria

- Contagens são por tenant (a cota do plano Rede vale para as 3 unidades).
- Usuários e unidades inativos não ocupam vaga; reativar exige vaga.
- A leitura do uso exige `admin.acessar` e step-up administrativo.
- Handoff por cota usa o registro de handoff já auditado
  (`motivo = cota_atendimentos_ia:<motivo>`).
- Alertas ficam em `fm_kordena_alertas_uso_ia_v1` (um por marco por mês,
  idempotente).

## Migrations

- `0074_kordena_ai_attendance_quota_v1`: aditiva, cria
  `fm_kordena_atendimentos_ia_v1` e `fm_kordena_alertas_uso_ia_v1` com
  `checkfirst`. Compatível com banco novo e upgrade; manifest atualizado.
- Nenhuma alteração em tabelas existentes.

## Rollback / fail-closed

- Chave de emergência: `FM_COMMERCIAL_PLAN_LIMITS_ENFORCEMENT=0` desliga todos
  os limites (unidades, usuários e cota de IA) sem deploy de código.
- Tenant sem conta comercial Kordena (legado) ou conta sem plano publicado:
  sem limite, como hoje.
- Conta com plano publicado mas sem projeção ou sem a capability: falha fechado
  (cadastro recusado com 409; Atendente passa para pessoa).
- Rollback de código: reverter o commit; as duas tabelas novas podem ficar.

## Testes

- `tests/integration/administracao/test_limites_plano_comercial.py` (11).
- `tests/unit/assistente_atendimento/test_cota_atendimento_ia_kordena.py` (9).
- `tests/api/test_admin_dashboard_http_contract.py` (rota de uso).
- Regressão: administração, comercial, admin HTTP e canal do Atendente.

## Painel do Proprietário — uso de IA (candidata)

- O Centro Administrativo consome a rota acima somente após a autenticação,
  `admin.acessar` e step-up. A identidade da sessão continua sendo a autoridade;
  a consulta não passa nem sobrescreve tenant/unidade por cabeçalho.
- A troca de usuário, tenant ou unidade descarta dados e cancela a solicitação
  anterior. Erros não viram contagem zero e permitem tentar de novo. Um backend
  que ainda não expõe a rota (404) não mostra o cartão.
- O painel apresenta o total mensal de WhatsApp, saldo, mês no horário de
  Brasília e marcos registrados. Não envia notificações e não amplia a cota
  para outros canais. Cota zero não é exibida como “ilimitado”.
- Sem mudanças no backend, persistência, migrações, catálogo/contratos ou
  permissões. Rollback: retirar o cartão sem desligar controles do backend.

## Pendências registradas (fora deste bloco)

1. Aviso ativo ao dono (WhatsApp ou e-mail) em 80% e 100%: hoje o alerta fica
   gravado e aparece na rota do painel; o envio ativo precisa de um destinatário
   com preferência "alertas de plano" no módulo de notificações internas.
2. A tela de uso do mês está implementada nesta candidata. Faltam CI da PR e
   aceite no ambiente de homologação; não ativar a cota nem a trava de assinatura por causa da tela.
3. Adicional do plano Rede (unidade extra R$ 249/mês com +3.000 atendimentos):
   não modelado; hoje `units.max = 3` é o teto.
4. Integração Cakto → Kordena (ativar a projeção a partir do pagamento).
5. Validação em PostgreSQL (bloqueio de linha da projeção serializa a contagem).

## STOP / gate

Sem merge e sem deploy: `production` publica automaticamente no Contabo. Merge e
deploy dependem do sim do dono do produto.
