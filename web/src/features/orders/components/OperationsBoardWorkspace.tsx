"use client";

import { AlertTriangle, ArrowUpRight, BrainCircuit, ClipboardList, RefreshCw, Search } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { ChannelChip, channelInfo } from "@/components/kordena/ChannelChip";
import { useAuthStore } from "@/features/auth/store/auth-store";
import { listOrders, type OrderCenterSummary } from "@/features/orders/services/orders-api";

const GROUPS = [
  { key: "novos", label: "Novos", statuses: ["rascunho", "aguardando_confirmacao"] },
  { key: "preparo", label: "Em preparo", statuses: ["confirmado", "enviado_producao", "em_preparo"] },
  { key: "prontos", label: "Prontos", statuses: ["pronto"] },
  { key: "saida", label: "Em rota / na mesa", statuses: ["em_expedicao", "saiu_entrega", "servido"] },
] as const;

const REFRESH_MS = 15000;
const PAGE_SIZE = 100;
/** Acima deste tempo, pedido ainda não pronto é sinalizado como atrasado. */
const LATE_SECONDS = 25 * 60;

function readable(value: string) {
  return value.replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

function money(value: string): string {
  const amount = Number(value);
  return Number.isFinite(amount)
    ? amount.toLocaleString("pt-BR", { style: "currency", currency: "BRL" })
    : value;
}

const FINANCIAL_LABELS: Record<string, string> = {
  ausente: "sem pagamento",
  pendente: "pagamento pendente",
  parcial: "pago em parte",
  confirmado: "pago",
};

function financialLabel(situacao: string): string {
  return FINANCIAL_LABELS[situacao] ?? readable(situacao).toLowerCase();
}

function elapsedLabel(seconds: number): string {
  const minutes = Math.max(1, Math.floor(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, "0")}`;
  return `${Math.floor(minutes / (24 * 60))} d`;
}

function shortOrder(id: string): string {
  const clean = id.replace(/^pedido[-_]?/i, "");
  return `#${clean.length <= 8 ? clean : clean.slice(-6)}`;
}

function elapsedSeconds(order: OrderCenterSummary, reference: Date | null): number {
  if (!reference) return 0;
  return Math.max(0, Math.floor((reference.getTime() - new Date(order.criado_em).getTime()) / 1000));
}

function isLate(order: OrderCenterSummary, reference: Date | null): boolean {
  const before = ["rascunho", "aguardando_confirmacao", "confirmado", "enviado_producao", "em_preparo"];
  return before.includes(order.status) && elapsedSeconds(order, reference) > LATE_SECONDS;
}

export function OperationsBoardWorkspace() {
  const auth = useAuthStore();
  const allowed = auth.permissions.includes("pedido.visualizar");
  const [orders, setOrders] = useState<OrderCenterSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [truncated, setTruncated] = useState(false);
  const [channel, setChannel] = useState<string>("todos");
  const [search, setSearch] = useState("");

  const refresh = useCallback(async () => {
    if (!allowed || auth.status !== "authenticated" || !auth.unitId) return;
    setLoading(true);
    try {
      const first = await listOrders({ pagina: 1, tamanhoPagina: PAGE_SIZE });
      // The V1 board is deliberately capped. Never claim global totals from a partial page.
      setOrders(first.itens);
      setTruncated(first.total > first.itens.length);
      setUpdatedAt(new Date());
      setError(null);
    } catch {
      setError("Não foi possível atualizar os pedidos. Os dados anteriores podem estar desatualizados.");
    } finally {
      setLoading(false);
    }
  }, [allowed, auth.status, auth.unitId]);

  useEffect(() => {
    if (!allowed || auth.status !== "authenticated" || !auth.unitId) return;
    const initial = window.setTimeout(() => void refresh(), 0);
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") void refresh();
    }, REFRESH_MS);
    return () => { window.clearTimeout(initial); window.clearInterval(interval); };
  }, [allowed, auth.status, auth.unitId, refresh]);

  const activeOrders = useMemo(
    () => orders.filter((order) => GROUPS.some((group) => (group.statuses as readonly string[]).includes(order.status))),
    [orders],
  );
  const channels = useMemo(() => {
    const counts = new Map<string, number>();
    for (const order of activeOrders) {
      const label = channelInfo(order.canal).label;
      counts.set(label, (counts.get(label) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [activeOrders]);
  const term = search.trim().toLowerCase();
  const shown = useMemo(
    () =>
      activeOrders.filter((order) => {
        if (channel !== "todos" && channelInfo(order.canal).label !== channel) return false;
        if (!term) return true;
        const haystack = [
          order.pedido_id,
          order.cliente_id ?? "",
          ...(order.itens_resumo ?? []).map((item) => `${item.nome} ${item.observacao ?? ""}`),
          ...(order.observacoes ?? []),
        ]
          .join(" ")
          .toLowerCase();
        return haystack.includes(term);
      }),
    [activeOrders, channel, term],
  );
  const groups = useMemo(() => GROUPS.map((group) => ({
    ...group,
    items: shown.filter((order) => (group.statuses as readonly string[]).includes(order.status)),
  })), [shown]);
  const lateAll = activeOrders.filter((order) => isLate(order, updatedAt));
  const lateHere = lateAll.filter((order) => channel === "todos" || channelInfo(order.canal).label === channel);

  if (auth.status !== "authenticated") {
    return <main className="p-8 text-slate-300">Aguardando autenticação...</main>;
  }
  if (!allowed) {
    return <main className="p-8 text-slate-300">Você não tem permissão para visualizar pedidos.</main>;
  }

  return (
    <main className="min-h-full bg-background px-4 py-7 text-slate-100 sm:px-8">
      <header className="mb-5 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-[0.2em] text-blue-300">Kordena · Operação</p>
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">Central de Operações</h1>
          <p className="mt-2 text-sm text-slate-400">Salão, balcão, delivery próprio, WhatsApp e marketplaces numa fila só. Visão de acompanhamento: nenhuma ação altera o estado operacional.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex min-h-10 items-center gap-2 rounded-xl border border-slate-700 bg-card px-3">
            <Search className="size-4 text-slate-400" aria-hidden="true" />
            <input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              aria-label="Buscar pedido, item ou observação"
              placeholder="Pedido, item, observação…"
              className="w-48 bg-transparent text-base text-slate-100 outline-none placeholder:text-slate-500 sm:text-sm"
            />
          </label>
          <button type="button" onClick={() => void refresh()} disabled={loading} className="inline-flex min-h-10 items-center gap-2 rounded-xl border border-slate-700 bg-card px-4 text-sm font-semibold hover:bg-secondary disabled:opacity-50">
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} /> {loading ? "Atualizando..." : "Atualizar"}
          </button>
        </div>
      </header>

      <div className="mb-4 flex flex-wrap gap-2" role="group" aria-label="Filtrar por canal">
        {[["todos", activeOrders.length] as const, ...channels].map(([name, count]) => (
          <button
            key={name}
            type="button"
            aria-pressed={channel === name}
            onClick={() => setChannel(name)}
            className={`min-h-9 rounded-full px-4 text-sm font-semibold ${channel === name ? "bg-[#2563eb] text-white" : "border border-slate-700 bg-card text-slate-300 hover:bg-secondary"}`}
          >
            {name === "todos" ? "Todos" : name} · {count}
          </button>
        ))}
      </div>

      {error && <div role="alert" className="mb-4 rounded-xl border border-amber-500/50 bg-amber-500/10 p-3 text-sm text-amber-200">{error}</div>}
      {lateHere.length > 0 ? (
        <div role="status" className="mb-4 flex items-center gap-2 rounded-xl border border-red-500/60 bg-red-500/10 px-4 py-3 text-sm text-red-200">
          <span className="size-2 shrink-0 rounded-full bg-red-500" />
          <span><b>{lateHere.length} atrasado(s){channel === "todos" ? " na casa" : ` em ${channel}`}:</b> {lateHere.map((order) => shortOrder(order.pedido_id)).join(", ")} passaram de 25 min sem ficar prontos.</span>
        </div>
      ) : lateAll.length > 0 ? (
        <div role="status" className="mb-4 flex items-center gap-2 rounded-xl border border-amber-500/50 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <span className="size-2 shrink-0 rounded-full bg-amber-500" />
          <span><b>Nenhum atraso em {channel}.</b> Alerta geral da casa: {lateAll.map((order) => shortOrder(order.pedido_id)).join(", ")} em outros canais.</span>
        </div>
      ) : null}
      {truncated && <div className="mb-4 rounded-xl border border-slate-700 p-3 text-sm text-slate-300">Exibindo somente os {orders.length} pedidos mais recentes retornados pela API. Consulte a Central de Pedidos para a lista completa.</div>}
      <div className="mb-4 flex flex-wrap gap-3 text-xs text-slate-400">
        <span>Atualização automática a cada 15 segundos enquanto a aba estiver visível.</span>
        <span>{updatedAt ? `Última atualização: ${updatedAt.toLocaleTimeString("pt-BR")}` : "Aguardando dados"}</span>
      </div>

      <section aria-label="Quadro de pedidos" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {groups.map((group) => (
          <div key={group.key} className="min-h-52 rounded-2xl border border-slate-800 bg-secondary p-3">
            <div className="mb-3 flex items-center justify-between px-1">
              <h2 className="text-sm font-semibold text-blue-300">{group.label}</h2>
              <span className="rounded-full bg-card px-2.5 py-0.5 text-xs font-bold">{group.items.length}{truncated ? "+" : ""}</span>
            </div>
            <div className="space-y-2.5">
              {group.items.length === 0 && <p className="rounded-xl border border-dashed border-slate-700 p-5 text-center text-sm text-slate-400">Nenhum pedido nesta etapa.</p>}
              {group.items.map((order) => {
                const late = isLate(order, updatedAt);
                const waited = elapsedLabel(elapsedSeconds(order, updatedAt));
                return (
                  <Link
                    key={order.pedido_id}
                    href="/pedidos"
                    className={[
                      "block rounded-xl border bg-card p-3 transition hover:border-blue-400",
                      late ? "border-red-500 shadow-[inset_5px_0_0_#ef4444]" : "border-slate-800",
                    ].join(" ")}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-bold" title={order.pedido_id}>{shortOrder(order.pedido_id)}</span>
                      <span className="flex items-center gap-1.5">
                        <ChannelChip channel={order.canal} />
                        <ArrowUpRight className="h-4 w-4 text-blue-300" aria-hidden="true" />
                      </span>
                    </div>
                    {order.itens_resumo && order.itens_resumo.length > 0 ? (
                      <ul className="mt-2 space-y-0.5 text-[13px] text-slate-200">
                        {order.itens_resumo.map((item, index) => (
                          <li key={`${item.nome}-${index}`}>
                            {item.quantidade}× {item.nome}
                            {item.observacao ? <span className="text-amber-300"> ({item.observacao})</span> : null}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mt-2 text-xs text-slate-300">{order.quantidade_itens} item(ns)</p>
                    )}
                    {(order.observacoes ?? []).map((note, index) => (
                      <p key={index} className="mt-1.5 rounded-md bg-amber-500/10 px-2 py-1 text-xs font-semibold text-amber-300">{note}</p>
                    ))}
                    <div className="mt-2 flex items-center justify-between gap-2 border-t border-slate-800 pt-2 text-xs">
                      <span className="text-slate-400">{readable(order.status)} · {financialLabel(order.financeiro.situacao)}</span>
                      <span className="flex items-center gap-2 whitespace-nowrap">
                        <b className={late ? "text-red-300" : "text-slate-400"}>{waited}</b>
                        <b>{money(order.total)}</b>
                      </span>
                    </div>
                    {order.possui_alerta && <p className="mt-2 flex items-center gap-1 text-xs text-amber-300"><AlertTriangle className="h-3 w-3" /> Requer atenção</p>}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </section>

      <section className="mt-6 grid gap-4 md:grid-cols-2">
        <Link href="/pedidos" className="rounded-2xl border border-slate-800 bg-card p-5 hover:border-blue-400">
          <ClipboardList className="mb-3 h-6 w-6 text-blue-300" />
          <h2 className="font-semibold">Central de Pedidos completa</h2>
          <p className="mt-1 text-sm text-slate-400">Filtros, detalhes, histórico e ações operacionais autorizadas.</p>
        </Link>
        {auth.permissions.includes("gerente_ia.consultar") && (
          <Link href="/gerente-ia" className="rounded-2xl border border-slate-800 bg-card p-5 hover:border-blue-400">
            <BrainCircuit className="mb-3 h-6 w-6 text-blue-300" />
            <h2 className="font-semibold">Gerente IA</h2>
            <p className="mt-1 text-sm text-slate-400">Consulte a inteligência operacional e confirme ações conforme as políticas existentes.</p>
          </Link>
        )}
      </section>
      <p className="mt-5 text-xs text-slate-500">A coluna Prontos usa o status comercial do pedido; o andamento por item e estação fica na Cozinha (KDS).</p>
    </main>
  );
}
