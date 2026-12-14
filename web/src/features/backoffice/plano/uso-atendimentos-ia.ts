export interface UsoAtendimentosIA {
  periodo: string;
  cota_aplicada: boolean;
  limite: number | null;
  em_uso: number;
  alertas: ("80" | "100")[];
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function parseUsoAtendimentosIA(value: unknown): UsoAtendimentosIA {
  if (!value || typeof value !== "object") throw new Error("Resposta de uso inválida.");
  const data = value as Record<string, unknown>;
  const { periodo, cota_aplicada, limite, em_uso, alertas } = data;
  if (
    typeof periodo !== "string" ||
    !/^\d{4}-(0[1-9]|1[0-2])$/.test(periodo) ||
    typeof cota_aplicada !== "boolean" ||
    (cota_aplicada ? !isCount(limite) : limite !== null) ||
    (limite !== null && !isCount(limite)) ||
    !isCount(em_uso) ||
    !Array.isArray(alertas) ||
    !alertas.every((alerta): alerta is "80" | "100" => alerta === "80" || alerta === "100")
  ) {
    throw new Error("Resposta de uso inválida.");
  }
  return { periodo, cota_aplicada, limite, em_uso, alertas: [...new Set(alertas)] };
}

export function resumirUsoAtendimentosIA(uso: UsoAtendimentosIA) {
  const limite = uso.limite;
  const restante = limite === null ? null : Math.max(0, limite - uso.em_uso);
  const progresso = limite === null || limite === 0
    ? null
    : Math.min(100, Math.floor((uso.em_uso / limite) * 100));
  return { restante, progresso };
}
