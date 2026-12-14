import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";

import { parseUsoAtendimentosIA, resumirUsoAtendimentosIA } from "../src/features/backoffice/plano/uso-atendimentos-ia.ts";

const example = {
  periodo: "2026-12", cota_aplicada: true, limite: 500, em_uso: 400, alertas: ["80"],
};

test("uso da cota traduz o contrato do mês sem inventar notificações", () => {
  assert.deepEqual(parseUsoAtendimentosIA(example), example);
  assert.deepEqual(resumirUsoAtendimentosIA(parseUsoAtendimentosIA(example)), {
    restante: 100, progresso: 80,
  });
  assert.deepEqual(parseUsoAtendimentosIA({ ...example, alertas: ["80", "80", "100"] }).alertas, ["80", "100"]);
});

test("limite ausente, zero e ultrapassado têm estados distintos", () => {
  for (const [patch, esperado] of [
    [{ cota_aplicada: false, limite: null }, { restante: null, progresso: null }],
    [{ limite: 0 }, { restante: 0, progresso: null }],
    [{ em_uso: 560 }, { restante: 0, progresso: 100 }],
  ]) {
    assert.deepEqual(resumirUsoAtendimentosIA(parseUsoAtendimentosIA({ ...example, ...patch })), esperado);
  }
});

test("resposta ausente ou inválida não vira uso de zero", () => {
  for (const value of [null, {}, { ...example, periodo: "2026-13" },
    { ...example, limite: -1 }, { ...example, em_uso: "400" },
    { ...example, alertas: ["99"] }, { ...example, cota_aplicada: false }]) {
    assert.throws(() => parseUsoAtendimentosIA(value), /Resposta de uso inválida/);
  }
});

test("tela usa sessão protegida e descarta requisição quando troca de escopo", () => {
  const read = (path) => fs.readFileSync(new URL(path, import.meta.url), "utf8");
  const home = read("../src/features/backoffice/components/BackofficeHome.tsx");
  const panel = read("../src/features/backoffice/plano/UsoAtendimentosIAPanel.tsx");
  assert.match(home, /auth\.permissions\.includes\("admin\.acessar"\)/);
  assert.match(home, /key=\{JSON\.stringify\(\[auth\.operator\.usuario_id, auth\.tenantId, auth\.unitId\]/);
  assert.match(panel, /apiRequest<unknown>\("\/v1\/admin\/plano\/uso-atendimentos-ia"/);
  assert.match(panel, /credentials: "include"/);
  assert.match(panel, /controller\.abort\(\)/);
  assert.doesNotMatch(panel, /X-Tenant-ID|X-Unit-ID/);
});
