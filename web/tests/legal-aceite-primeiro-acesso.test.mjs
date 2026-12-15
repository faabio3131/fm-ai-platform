import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

const layout = fs.readFileSync("src/app/layout.tsx", "utf8");
const guard = fs.readFileSync("src/features/legal/components/LegalAcceptanceGuard.tsx", "utf8");
const notice = fs.readFileSync("src/features/legal/components/CookieNotice.tsx", "utf8");
const legalApi = fs.readFileSync("src/features/legal/services/legal-api.ts", "utf8");
const signup = fs.readFileSync("src/app/signup/page.tsx", "utf8");

test("aceite jurídico fica entre a sessão e o acesso comercial", () => {
  assert.match(
    layout,
    /<AuthSessionGuard>\s*<LegalAcceptanceGuard>\s*<CommercialAccessGuard>/,
  );
  assert.match(layout, /<CookieNotice \/>/);
});

test("tela de aceite só aparece quando o servidor liga a exigência", () => {
  assert.match(guard, /!status\.enforced/);
  assert.match(guard, /!status\.blocked/);
  assert.match(guard, /"\/legal"/);
  assert.match(guard, /acceptLegalDocuments\(status\.pending\)/);
  assert.match(guard, /disabled=\{!checked \|\| saving\}/);
});

test("aceite envia versão e hash ao servidor com a sessão", () => {
  assert.match(legalApi, /\/v1\/legal\/acceptance/);
  assert.match(legalApi, /accepted: true, legal_documents: legalDocuments/);
  assert.match(legalApi, /credentials: "include"/);
  assert.match(legalApi, /"refund" \| "cookies"/);
});

test("aviso de cookies informa sem rastrear e aponta para o aviso completo", () => {
  assert.match(notice, /kordena-cookie-notice/);
  assert.match(notice, /\/legal\/cookies/);
  assert.doesNotMatch(notice, /gtag|analytics|fbq/i);
});

test("cadastro mostra reembolso e cookies junto dos demais documentos", () => {
  assert.match(signup, /\/legal\/reembolso/);
  assert.match(signup, /\/legal\/cookies/);
  assert.match(signup, /terms && privacy && dpa && refund && cookies/);
  assert.ok(fs.existsSync("src/app/legal/reembolso/page.tsx"));
  assert.ok(fs.existsSync("src/app/legal/cookies/page.tsx"));
});
