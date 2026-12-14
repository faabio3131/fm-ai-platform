"use client";

import { useEffect, useState } from "react";

import { ApiError, apiRequest } from "@/lib/api";

import {
  parseUsoAtendimentosIA,
  resumirUsoAtendimentosIA,
  type UsoAtendimentosIA,
} from "./uso-atendimentos-ia";

type UsageState =
  | { status: "loading" | "unavailable" | "error" }
  | { status: "ready"; uso: UsoAtendimentosIA };

const numbers = new Intl.NumberFormat("pt-BR");
const month = new Intl.DateTimeFormat("pt-BR", {
  month: "long", year: "numeric", timeZone: "UTC",
});

export function UsoAtendimentosIAPanel() {
  const [state, setState] = useState<UsageState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void apiRequest<unknown>("/v1/admin/plano/uso-atendimentos-ia", {
      method: "GET",
      credentials: "include",
      headers: { Accept: "application/json" },
      signal: controller.signal,
    }).then((payload) => {
      if (!controller.signal.aborted) {
        setState({ status: "ready", uso: parseUsoAtendimentosIA(payload) });
      }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setState({
          status: error instanceof ApiError && error.status === 404 ? "unavailable" : "error",
        });
      }
    });
    return () => controller.abort();
  }, [attempt]);

  if (state.status === "unavailable") return null;
  const uso = state.status === "ready" ? state.uso : null;
  const summary = uso ? resumirUsoAtendimentosIA(uso) : null;

  return (
    <section aria-labelledby="admin-uso-atendimentos-ia" className="rounded-2xl border border-slate-700/60 bg-card p-4 sm:p-5">
      <h2 id="admin-uso-atendimentos-ia" className="text-base font-bold text-slate-50">Atendimentos de IA no WhatsApp</h2>
      {state.status === "loading" ? (
        <p role="status" className="mt-2 text-sm text-slate-300">Consultando uso do plano…</p>
      ) : null}
      {state.status === "error" ? (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-sm text-slate-300">
          <p role="status">Não foi possível consultar o uso do plano.</p>
          <button type="button" className="font-semibold text-sky-300 underline" onClick={() => {
            setState({ status: "loading" });
            setAttempt((current) => current + 1);
          }}>Tentar novamente</button>
        </div>
      ) : null}
      {uso && summary ? (
        <div className="mt-2 space-y-2 text-sm text-slate-300">
          <p>Período: {month.format(new Date(`${uso.periodo}-01T00:00:00Z`))} (horário de Brasília).</p>
          {uso.cota_aplicada && uso.limite !== null && summary.restante !== null ? (
            <>
              <p><strong className="text-slate-50">{numbers.format(uso.em_uso)} de {numbers.format(uso.limite)}</strong> atendimentos registrados · {numbers.format(summary.restante)} disponíveis.</p>
              {summary.progresso !== null ? (
                <progress className="h-2 w-full accent-sky-400" value={summary.progresso} max={100} aria-label="Percentual da cota de IA usada" />
              ) : null}
              {summary.restante === 0 ? <p>Sem saldo para novos atendimentos de IA.</p> : null}
            </>
          ) : <p>Não há cota sendo aplicada neste momento.</p>}
          {uso.alertas.length > 0 ? <p>Marcos registrados neste mês: {uso.alertas.map((item) => `${item}%`).join(", ")}.</p> : null}
        </div>
      ) : null}
    </section>
  );
}
