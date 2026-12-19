# Kordena — aceite jurídico no primeiro acesso (design, 2026-12-15)

## Por que

Quem compra pelo checkout da Cakto recebe a conta sem passar pelo cadastro
público e, portanto, sem aceitar os documentos jurídicos. Além disso, faltavam
a Política de Reembolso e Cancelamento e o Aviso de Cookies, e os Termos e a
Política de Privacidade não descreviam a Cakto como intermediadora nem o
cancelamento ao fim do ciclo.

## O que muda

1. **Documentos** (`docs/legal/`):
   - Termos de Uso v1.1 (substitui a v1.0 em 15/12/2026 00:00 BRT).
   - Política de Privacidade e LGPD v1.1 (idem).
   - Política de Reembolso e Cancelamento v1.0 (nova): arrependimento de 7 dias
     (art. 49 do CDC) na primeira contratação, cancelamento sem multa com acesso
     até o fim do período pago, reembolso cortando o acesso na hora,
     chargeback suspendendo o acesso.
   - Aviso de Cookies v1.0 (novo): só cookies necessários e armazenamento
     local de preferência; sem publicidade nem rastreamento.
   - DPA continua v1.0.
2. **Versionamento** (`core/comercial/legal.py`): tipos `refund` e `cookies`;
   v1.0 de termos e privacidade passam a expirar na vigência da v1.1. Um tipo
   ainda não introduzido em uma data não é exigido naquela data, então o
   conjunto histórico v1 (3 documentos) continua reproduzível.
3. **Prova do aceite**: tabela `fm_legal_acceptances_v1` (migração
   `0075_legal_acceptances_v1`, só cria tabela) com pessoa, conta, usuário,
   tipo, versão, SHA-256, ação, canal, data, IP, navegador e correlation id.
   Única por (pessoa, tipo, versão, hash). Cada aceite também gera linha em
   `CommercialAuditORM` (`commercial.legal.<ação>`, sem IP).
4. **API** (`http_api/legal_acceptance.py`): `GET /v1/legal/acceptance`
   (pendências e se a exigência está ligada) e `POST /v1/legal/acceptance`
   (aceite com versão e hash exatos de todos os documentos vigentes).
5. **IP** (`http_api/client_ip.py`): `X-Forwarded-For`/`X-Real-IP` só são
   lidos quando a conexão vem de um proxy confiável
   (`FM_TRUSTED_PROXY_IPS`, padrão 127.0.0.1 e ::1). Cabeçalho vindo de fora é
   ignorado.
6. **Bloqueio** (middleware `legal_acceptance_gate` em `frontend_app.py`):
   para quem tem papel ADMINISTRADOR e tem documento pendente, as rotas
   operacionais `/v1/*` devolvem 403 `legal_acceptance_required`. Ficam livres
   `/v1/auth`, `/v1/public`, `/v1/legal`, `/v1/commercial`,
   `/v1/admin/commercial` e `/v1/control-plane`.
7. **Web**: `LegalAcceptanceGuard` entre a sessão e o acesso comercial, páginas
   `/legal/reembolso` e `/legal/cookies`, aviso de cookies, e o cadastro
   passa a listar os cinco documentos.

## Autoridade e contratos

- Quem aceita: a pessoa (`identity_user_id`; sem ela, chave legada
  `legacy:<tenant>:<usuario>`). Quem precisa aceitar para operar: papel
  ADMINISTRADOR, que é quem contrata. Demais papéis não são bloqueados.
- O texto aceito é o vigente no servidor, conferido por versão e SHA-256. Texto
  diferente é recusado (`legal_acceptance_document_hash_invalid` /
  `_version_invalid`); aceite parcial é recusado
  (`legal_acceptance_documents_required`).
- Versão nova de um documento volta a pedir aceite só daquele documento.

## Tenant, RBAC e auditoria

- A tabela guarda `tenant_id` e `usuario_id` para consulta por conta; a chave
  de unicidade é por pessoa.
- Nenhuma permissão nova. O bloqueio só olha o papel.
- Auditoria comercial por documento aceito; o IP fica só na tabela de prova.

## Ligar, desligar e reverter

- `FM_LEGAL_ACCEPTANCE_ENFORCEMENT` desligado por padrão. Desligado, a API
  responde e grava aceites, mas ninguém é bloqueado e a tela não aparece
  (`enforced=false`). **Estado em 19/12/2026:** ligado em produção
  (`FM_LEGAL_ACCEPTANCE_ENFORCEMENT=1`).
- Falha de banco no bloqueio devolve 503 rastreável (mesmo padrão do gate
  comercial). Falha de leitura na tela não libera nada: com a exigência
  ligada, a API bloqueia de qualquer forma.
- Reverter: desligar a variável. A migração só cria tabela; não há dado
  alterado para desfazer.

## Testes

- `tests/unit/comercial/test_legal_documents.py` (versões, janela sem
  sobreposição, conteúdo da política de reembolso).
- `tests/unit/comercial/test_legal_acceptance_application.py`.
- `tests/api/test_legal_acceptance_http_contract.py` (bloqueio, aceite, IP via
  proxy, desligado por padrão, papel sem exigência).
- `tests/unit/security/test_client_ip.py`.
- `web/tests/legal-aceite-primeiro-acesso.test.mjs`.
- Workflow `kordena-legal-acceptance-v1.yml` ampliado para os arquivos novos.

## Pendências antes de publicar

**Estado em 19/12/2026:** publicado. Revisão por advogado dispensada pelo
Fábio; termos 1.2 com CNPJ e endereço da FM TECNOLOGIA IA LTDA (#274);
webhook da Cakto ligado. Itens abaixo mantidos como histórico; o que segue
aberto está em `docs/finalization/KORDENA_CAKTO_PRODUCAO_EVIDENCIA_2026-12-19.md`.

- Nada aqui é parecer jurídico.
- Rever a data de vigência da v1.1 (`_EFFECTIVE_V1_1`) para a data real de
  publicação.
- Confirmar no servidor que o nginx envia `X-Forwarded-For`/`X-Real-IP` e que
  o proxy está em `FM_TRUSTED_PROXY_IPS`; sem isso o IP gravado será o do
  proxy.
- Identificação da prestadora: os textos 1.1, reembolso e cookies usam o que o rodapé do site da FM mostra (nome FM Tecnologia IA, comercial@fmtecnologiaia.com.br, WhatsApp (11) 97835-0851). O rodapé não mostra CNPJ nem endereço, e o próprio site marca a identidade fiscal como pendente de verificação; esses dois campos seguem pendentes. O DPA 1.0 não foi alterado (mudaria o hash de um documento já aceito).
- Merge, deploy e ligar o webhook da Cakto continuam dependendo do sim do
  Fábio.
