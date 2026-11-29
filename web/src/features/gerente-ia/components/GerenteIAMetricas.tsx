"use client";

import { useEffect, useState } from "react";

import { obterMetricasGerenteIA, type GerenteIAMetricas } from "@/features/gerente-ia/services/gerente-ia-api";

const ACOES: Record<string, string> = {
  sugerir_compra: "Sugestão de compra",
  preparar_campanha: "Campanha",
  priorizar_pedido: "Priorizar pedido",
  pausar_produto: "Pausar produto",
  gerar_relatorio: "Relatório",
};

/** Quanto o Core propôs e quanto a equipe aprovou, a partir das ações registradas. */
export function GerenteIAMetricasPanel() {
  const [data, setData] = useState<GerenteIAMetricas | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    obterMetricasGerenteIA(30)
      .then((next) => {
        if (!cancelled) setData(next);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (failed || !data) return null;
  const rate = data.taxa_aprovacao === null ? "—" : `${Math.round(data.taxa_aprovacao * 100)}%`;
  const cards: [string, string, string][] = [
    ["Ações propostas", String(data.propostas), `últimos ${data.dias} dias`],
    ["Aprovadas e executadas", String(data.executadas), "confirmadas por uma pessoa"],
    ["Aguardando decisão", String(data.pendentes), "ainda dentro do prazo"],
    ["Taxa de aprovação", rate, "entre as já decididas"],
  ];
  return (
    <section className="kordena-panel-dark rounded-[1.35rem] p-4" aria-label="Resultados do Gerente IA">
      <p className="text-xs font-black uppercase tracking-[0.2em] text-sky-300">Resultados do Core</p>
      <div className="mt-3 grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
        {cards.map(([label, value, hint]) => (
          <div key={label} className="rounded-xl border border-white/[0.06] bg-slate-950/55 p-3">
            <p className="text-xs text-slate-400">{label}</p>
            <p className="mt-1 text-2xl font-black tabular-nums text-white">{value}</p>
            <p className="text-xs text-slate-500">{hint}</p>
          </div>
        ))}
      </div>
      {data.por_acao.length ? (
        <p className="mt-3 text-xs text-slate-400">
          {data.por_acao
            .slice(0, 4)
            .map((item) => `${ACOES[item.acao] ?? item.acao.replace(/_/g, " ")}: ${item.executadas}/${item.propostas}`)
            .join(" · ")}
        </p>
      ) : (
        <p className="mt-3 text-xs text-slate-500">Nenhuma ação proposta nos últimos {data.dias} dias.</p>
      )}
    </section>
  );
}
