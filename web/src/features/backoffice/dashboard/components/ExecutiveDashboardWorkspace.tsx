"use client";

import {
  BadgeDollarSign,
  Boxes,
  CircleDollarSign,
  LoaderCircle,
  PackageCheck,
  ReceiptText,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Truck,
  Users,
} from "lucide-react";
import { ChannelChip } from "@/components/kordena/ChannelChip";
import { useCallback, useEffect, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/features/auth/store/auth-store";
import {
  obterPainelExecutivo,
  type PainelExecutivo,
} from "@/features/backoffice/dashboard/services/dashboard-api";

function moeda(valor: string | null): string {
  if (valor === null) return "Não disponível";
  return new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
  }).format(Number(valor));
}

function quantidade(valor: string): string {
  return new Intl.NumberFormat("pt-BR", {
    minimumFractionDigits: 3,
    maximumFractionDigits: 3,
  }).format(Number(valor));
}

function rotuloStatus(status: string): string {
  return status.replaceAll("_", " ");
}

export function ExecutiveDashboardWorkspace() {
  const auth = useAuthStore();
  const [painel, setPainel] = useState<PainelExecutivo | null>(null);
  const [loading, setLoading] = useState(true);
  const [erro, setErro] = useState<string | null>(null);

  const carregar = useCallback(async () => {
    setLoading(true);
    setErro(null);
    try {
      setPainel(await obterPainelExecutivo());
    } catch {
      setPainel(null);
      setErro("Não foi possível carregar os indicadores desta unidade.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (auth.status !== "authenticated" || !auth.unitId) return;
    const timeoutId = window.setTimeout(() => void carregar(), 0);
    return () => window.clearTimeout(timeoutId);
  }, [auth.status, auth.unitId, carregar]);

  return (
    <main className="kordena-page-dark min-h-full p-4 text-slate-100 sm:p-5 lg:p-6">
      <div className="kordena-enter mx-auto max-w-[1500px] space-y-4">
        <header className="relative overflow-hidden rounded-[1.5rem] border border-blue-400/15 bg-card p-4 shadow-[0_24px_58px_-42px_rgba(37,99,235,0.62)] sm:p-5">
          <div className="kordena-grid pointer-events-none absolute inset-0 opacity-55" />
          <div className="relative flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="max-w-3xl">
              <div className="inline-flex items-center gap-2 rounded-full border border-amber-400/15 bg-amber-400/[0.07] px-2.5 py-1 text-[11px] font-bold text-amber-200">
                <ShieldCheck className="size-3.5" />
                Proprietário · Unidade ativa
              </div>
              <p className="mt-3 text-[11px] font-black uppercase tracking-[0.2em] text-sky-300">Intelligence cockpit</p>
              <h1 className="mt-1.5 text-2xl font-black tracking-[-0.035em] sm:text-3xl">
                Dashboard Financeiro e Indicadores
              </h1>
              <p className="mt-1.5 max-w-3xl text-[13px] leading-5 text-slate-400">
                Dados consolidados pelas autoridades existentes de pedidos, pagamentos, estoque e entrega.
              </p>
            </div>
            <div className="flex flex-col gap-3 sm:flex-row lg:items-center">
              <div className="hidden items-center gap-2 rounded-xl border border-blue-400/15 bg-blue-400/[0.06] px-3 py-2 text-[11px] text-slate-400 xl:flex">
                <Sparkles className="size-4 text-sky-300" />
                Fonte de verdade preservada
              </div>
              <Button
                variant="outline"
                className="border-white/10 bg-white/[0.05] text-white shadow-none hover:border-blue-400/30 hover:bg-white/[0.08] hover:text-white"
                onClick={() => void carregar()}
                disabled={loading}
              >
                <RefreshCw className={loading ? "animate-spin" : ""} /> Atualizar
              </Button>
            </div>
          </div>
        </header>

        {erro ? (
          <div role="status" className="rounded-2xl border border-red-500/25 bg-red-500/10 px-4 py-3 text-sm text-red-100">
            {erro}
          </div>
        ) : null}

        {loading ? (
          <div className="kordena-panel-dark flex min-h-72 items-center justify-center gap-3 rounded-[1.75rem] text-sm text-slate-400">
            <LoaderCircle className="size-5 animate-spin text-blue-400" /> Carregando indicadores…
          </div>
        ) : painel ? (
          <>
            <section className="grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
              <Metric icon={CircleDollarSign} label="Vendas reconhecidas" value={moeda(painel.financeiro.vendas_reconhecidas)} accent="emerald" />
              <Metric icon={ReceiptText} label="Ticket médio" value={moeda(painel.financeiro.ticket_medio)} />
              <Metric icon={BadgeDollarSign} label="Pagamentos recebidos" value={moeda(painel.financeiro.pagamentos_pagos)} accent="sky" />
              <Metric icon={ReceiptText} label="Saldo pendente" value={moeda(painel.financeiro.pagamentos_pendentes)} accent="amber" />
              <Metric icon={PackageCheck} label="Pedidos" value={String(painel.operacional.pedidos)} />
              <Metric icon={Users} label="Usuários ativos" value={String(painel.operacional.usuarios_ativos)} accent="sky" />
              <Metric icon={BadgeDollarSign} label="Recebido em dinheiro" value={moeda(painel.financeiro.recebido_dinheiro)} accent="emerald" />
              <Metric icon={CircleDollarSign} label="Pagamentos estornados" value={moeda(painel.financeiro.pagamentos_estornados)} accent="amber" />
            </section>

            <section className="grid gap-3 xl:grid-cols-2">
              <Panel title="CMV e margem atuais" icon={CircleDollarSign}>
                <DataRow label="CMV estimado atual" value={moeda(painel.financeiro.cmv_estimado_atual)} />
                <DataRow label="Margem estimada atual" value={moeda(painel.financeiro.margem_estimada_atual)} />
                <DataRow label="Cobertura do CMV" value={`${Number(painel.financeiro.cobertura_cmv_itens_pct).toFixed(1)}%`} />
              </Panel>

              <Panel title="Estoque e integrações" icon={Boxes}>
                <DataRow label="Saldo físico agregado" value={quantidade(painel.operacional.estoque_fisico_total)} />
                <DataRow label="Saldo reservado agregado" value={quantidade(painel.operacional.estoque_reservado_total)} />
                <DataRow label="Integrações homologadas" value={`${painel.operacional.integracoes_homologadas}/${painel.operacional.integracoes_configuradas}`} />
              </Panel>
            </section>

            <Panel title="Canal próprio × marketplaces" icon={CircleDollarSign}>
              <ChannelSplit rows={painel.financeiro.vendas_por_canal ?? []} />
            </Panel>

            <Panel title="Delivery e entrega" icon={Truck}>
              {painel.operacional.entregas_por_status.length === 0 ? (
                <p className="text-sm text-slate-400">Nenhuma entrega registrada no escopo atual.</p>
              ) : (
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  {painel.operacional.entregas_por_status.map((item) => (
                    <div key={item.status} className="rounded-xl border border-white/[0.06] bg-slate-950/55 p-3">
                      <p className="text-[10px] font-black uppercase tracking-[0.14em] text-slate-500">
                        {rotuloStatus(item.status)}
                      </p>
                      <p className="mt-1.5 text-2xl font-black tabular-nums text-white">{item.quantidade}</p>
                    </div>
                  ))}
                </div>
              )}
            </Panel>
          </>
        ) : null}
      </div>
    </main>
  );
}

const MARKETPLACE_CHANNELS = new Set(["ifood", "food99", "keeta", "marketplace"]);

function ChannelSplit({ rows }: { rows: { canal: string; quantidade: number; valor: string }[] }) {
  const total = rows.reduce((sum, row) => sum + Number(row.valor), 0);
  if (!rows.length || total <= 0) {
    return <p className="text-sm text-slate-400">Nenhuma venda reconhecida no escopo atual.</p>;
  }
  const marketplaces = rows.filter((row) => MARKETPLACE_CHANNELS.has(row.canal)).reduce((sum, row) => sum + Number(row.valor), 0);
  const own = total - marketplaces;
  const bar = (part: number, color: string) => (
    <div className="h-2 overflow-hidden rounded-full bg-slate-800"><div className="h-full rounded-full" style={{ width: `${(part / total) * 100}%`, background: color }} /></div>
  );
  const pct = (part: number) => `${((part / total) * 100).toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;
  return (
    <div className="space-y-3">
      <div>
        <div className="mb-1 flex justify-between text-sm"><span className="text-slate-300">Canal próprio (salão, balcão, delivery, WhatsApp)</span><b>{moeda(String(own))} · {pct(own)}</b></div>
        {bar(own, "var(--primary)")}
      </div>
      <div>
        <div className="mb-1 flex justify-between text-sm"><span className="text-slate-300">Marketplaces (iFood, 99Food, Keeta)</span><b>{moeda(String(marketplaces))} · {pct(marketplaces)}</b></div>
        {bar(marketplaces, "var(--warning)")}
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {rows.map((row) => (
          <div key={row.canal} className="flex items-center justify-between gap-2 rounded-xl border border-white/[0.06] bg-slate-950/55 px-3 py-2">
            <ChannelChip channel={row.canal} />
            <span className="text-sm tabular-nums text-slate-200">{row.quantidade} · {moeda(row.valor)}</span>
          </div>
        ))}
      </div>
      <p className="text-xs text-slate-500">A comissão de cada marketplace depende do contrato da loja e não é estimada aqui.</p>
    </div>
  );
}

function Metric({
  icon: Icon,
  label,
  value,
  accent = "blue",
}: {
  icon: typeof CircleDollarSign;
  label: string;
  value: string;
  accent?: "blue" | "sky" | "emerald" | "amber";
}) {
  const accentClass = {
    blue: "bg-blue-400/10 text-blue-300 ring-blue-400/15",
    sky: "bg-sky-400/10 text-sky-300 ring-sky-400/15",
    emerald: "bg-emerald-400/10 text-emerald-300 ring-emerald-400/15",
    amber: "bg-amber-400/10 text-amber-300 ring-amber-400/15",
  }[accent];

  return (
    <div className="kordena-panel-dark group rounded-[1.25rem] p-3.5 transition-all duration-200 hover:-translate-y-0.5 hover:border-blue-400/20">
      <div className={`flex size-9 items-center justify-center rounded-lg ring-1 ${accentClass}`}>
        <Icon className="size-5" />
      </div>
      <p className="mt-3 text-[10px] font-black uppercase tracking-[0.13em] text-slate-500">{label}</p>
      <p className="mt-1.5 text-xl font-black tabular-nums tracking-tight text-white">{value}</p>
    </div>
  );
}

function Panel({ title, icon: Icon, children }: { title: string; icon: typeof CircleDollarSign; children: ReactNode }) {
  return (
    <section className="kordena-panel-dark rounded-[1.5rem] p-4">
      <div className="mb-3 flex items-center gap-2.5">
        <span className="flex size-9 items-center justify-center rounded-xl bg-blue-400/10 text-blue-300 ring-1 ring-blue-400/15">
          <Icon className="size-4" />
        </span>
        <h2 className="font-bold text-white">{title}</h2>
      </div>
      <div className="space-y-2">{children}</div>
    </section>
  );
}

function DataRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between gap-4 rounded-xl border border-white/[0.05] bg-slate-950/50 px-3.5 py-2.5">
      <span className="text-sm text-slate-400">{label}</span>
      <strong className="text-right tabular-nums text-white">{value}</strong>
    </div>
  );
}
