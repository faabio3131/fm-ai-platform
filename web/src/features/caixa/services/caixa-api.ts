"use client";

import { API_BASE_URL } from "@/lib/api";

export interface CaixaMovimento {
  movimento_id: string;
  tipo: "sangria" | "suprimento";
  valor: string;
  motivo: string;
  usuario_id: string;
  criado_em: string;
}

export interface CaixaTurno {
  turno_id: string;
  status: "aberto" | "fechado";
  versao: number;
  aberto_em: string;
  aberto_por: string;
  fechado_em: string | null;
  fechado_por: string | null;
  fundo_troco: string;
  dinheiro_vendas: string;
  suprimentos: string;
  sangrias: string;
  esperado: string;
  contado: string | null;
  diferenca: string | null;
  observacao: string | null;
  movimentos: CaixaMovimento[];
}

export interface CaixaSituacao {
  turno_aberto: CaixaTurno | null;
  ultimo_fechado: CaixaTurno | null;
}

export class CaixaApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code?: string,
  ) {
    super(message);
    this.name = "CaixaApiError";
  }
}

async function request<T>(path: string, init: RequestInit = {}, idempotencyKey?: string): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  headers.set("X-Correlation-ID", crypto.randomUUID());
  if (init.body !== undefined) headers.set("Content-Type", "application/json");
  if (idempotencyKey) headers.set("Idempotency-Key", idempotencyKey);
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers,
    credentials: "include",
    cache: "no-store",
  });
  if (!response.ok) {
    let code: string | undefined;
    try {
      const body = (await response.json()) as { erro?: unknown };
      if (typeof body.erro === "string") code = body.erro;
    } catch {
      code = undefined;
    }
    throw new CaixaApiError(`Caixa respondeu HTTP ${response.status}`, response.status, code);
  }
  return (await response.json()) as T;
}

export function obterSituacaoCaixa(): Promise<CaixaSituacao> {
  return request("/v1/caixa/turno", { method: "GET" });
}

export function abrirTurno(fundoTroco: string, idempotencyKey: string): Promise<CaixaTurno> {
  return request(
    "/v1/caixa/turno/abrir",
    { method: "POST", body: JSON.stringify({ fundo_troco: fundoTroco }) },
    idempotencyKey,
  );
}

export function registrarMovimento(
  tipo: "sangria" | "suprimento",
  valor: string,
  motivo: string,
  idempotencyKey: string,
): Promise<CaixaTurno> {
  return request(
    "/v1/caixa/turno/movimentos",
    { method: "POST", body: JSON.stringify({ tipo, valor, motivo }) },
    idempotencyKey,
  );
}

export function fecharTurno(valorContado: string, versaoEsperada: number, observacao: string): Promise<CaixaTurno> {
  return request("/v1/caixa/turno/fechar", {
    method: "POST",
    body: JSON.stringify({ valor_contado: valorContado, versao_esperada: versaoEsperada, observacao }),
  });
}
