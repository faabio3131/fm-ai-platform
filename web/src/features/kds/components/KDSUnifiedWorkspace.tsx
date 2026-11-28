"use client";

import {
  ArrowLeft,
  ChefHat,
  CircleDot,
  RefreshCw,
  ShieldAlert,
  Wifi,
  WifiOff,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { KDSRoutingPanel } from "@/features/kds/components/KDSRoutingPanel";
import { isKdsTicketLate, KDSTicketCard, kdsOrderLabel } from "@/features/kds/components/KDSTicketCard";
import {
  clearKdsSession,
  fetchKdsQueue,
  fetchKdsSectors,
  KdsApiError,
  transitionKds,
  type KdsDestination,
  type KdsTicket,
} from "@/features/kds/services/kds-api";
import {
  kdsActions,
  useKdsStore,
  useVisibleKdsTickets,
} from "@/features/kds/store/kds-store";
import { useAuthStore } from "@/features/auth/store/auth-store";

const KDS_PERMISSION = "producao.visualizar";
const PRODUCTION_STATUSES = new Set(["aguardando", "aceita", "em_preparo", "pausada"]);

function errorMessage(caught: unknown, fallback: string): string {
  if (caught instanceof KdsApiError) {
    return caught.code ? `${caught.message} · ${caught.code}` : caught.message;
  }
  return caught instanceof Error ? caught.message : fallback;
}

export function KDSUnifiedWorkspace() {
  const auth = useAuthStore();
  const kds = useKdsStore();
  const visibleTickets = useVisibleKdsTickets();
  const [ready, setReady] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [busyTicket, setBusyTicket] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const allowed = auth.permissions.includes(KDS_PERMISSION);

  const refreshQueue = useCallback(
    async (silent = false) => {
      if (!silent) setRefreshing(true);
      try {
        const queue = await fetchKdsQueue(kds.setorId ?? undefined);
        kdsActions.setQueue(queue);
        if (!silent) setError(null);
      } catch (caught) {
        setError(errorMessage(caught, "Falha ao atualizar a fila da cozinha."));
      } finally {
        if (!silent) setRefreshing(false);
      }
    },
    [kds.setorId],
  );

  useEffect(() => {
    if (auth.status !== "authenticated" || !allowed || !auth.unitId) return;
    let cancelled = false;
    const timeoutId = window.setTimeout(() => {
      if (cancelled) return;
      clearKdsSession();
      kdsActions.reset();
      setReady(false);
      setError(null);

      void Promise.all([fetchKdsSectors(), fetchKdsQueue()])
        .then(([setores, queue]) => {
          if (cancelled) return;
          kdsActions.setSectors(setores);
          kdsActions.setQueue(queue);
          kdsActions.setSector(null);
          setReady(true);
        })
        .catch((caught: unknown) => {
          if (cancelled) return;
          setError(errorMessage(caught, "Falha ao abrir a estação KDS."));
        });
    }, 0);

    return () => {
      cancelled = true;
      window.clearTimeout(timeoutId);
    };
  }, [auth.status, auth.unitId, allowed]);

  useEffect(() => {
    if (!ready) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshQueue(true);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [ready, refreshQueue]);

  async function selectSector(setorId: string | null) {
    kdsActions.setSector(setorId);
    setRefreshing(true);
    setError(null);
    try {
      const queue = await fetchKdsQueue(setorId ?? undefined);
      kdsActions.setQueue(queue);
    } catch (caught) {
      setError(errorMessage(caught, "Falha ao filtrar a estação de preparo."));
    } finally {
      setRefreshing(false);
    }
  }

  async function handleTransition(ticket: KdsTicket, destino: KdsDestination) {
    setBusyTicket(ticket.producao_id);
    setError(null);
    try {
      const result = await transitionKds({
        producao_id: ticket.producao_id,
        destino,
        versao_esperada: ticket.versao,
        motivo: null,
      });
      kdsActions.applyTransition(result);
      await refreshQueue(true);
    } catch (caught) {
      if (caught instanceof KdsApiError && caught.status === 409) {
        await refreshQueue(true);
        setError("O ticket mudou em outro terminal. A fila foi atualizada; revise o estado antes de tentar novamente.");
      } else {
        setError(errorMessage(caught, "Falha ao avançar o status de produção."));
      }
    } finally {
      setBusyTicket(null);
    }
  }

  const productionTickets = useMemo(
    () => visibleTickets.filter((ticket) => PRODUCTION_STATUSES.has(ticket.status)),
    [visibleTickets],
  );
  const readyTickets = useMemo(
    () => visibleTickets.filter((ticket) => ticket.status === "pronta"),
    [visibleTickets],
  );
  const columns = useMemo(() => {
    const sectors = kds.setorId
      ? kds.setores.filter((sector) => sector.setor_id === kds.setorId)
      : kds.setores.filter((sector) => sector.ativo);
    return sectors.map((sector) => ({
      sector,
      tickets: productionTickets
        .filter((ticket) => ticket.setor_id === sector.setor_id)
        .sort((a, b) => new Date(a.criado_em).getTime() - new Date(b.criado_em).getTime()),
    }));
  }, [kds.setorId, kds.setores, productionTickets]);
  const toPrepare = useMemo(() => {
    const totals = new Map<string, number>();
    for (const ticket of productionTickets) {
      for (const item of ticket.itens) {
        totals.set(item.nome, (totals.get(item.nome) ?? 0) + Number(item.quantidade || 0));
      }
    }
    return [...totals.entries()].sort((a, b) => b[1] - a[1]);
  }, [productionTickets]);
  const lateCount = productionTickets.filter((ticket) =>
    isKdsTicketLate(ticket, Math.max(0, Math.floor((Date.parse(kds.atualizadoEm ?? "") - Date.parse(ticket.criado_em)) / 1000)) || 0),
  ).length;
  const sectorCount = (setorId: string | null) =>
    kds.tickets.filter(
      (ticket) => PRODUCTION_STATUSES.has(ticket.status) && (setorId === null || ticket.setor_id === setorId),
    ).length;

  if (auth.status === "authenticated" && !allowed) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background px-6 text-slate-100">
        <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-card p-6">
          <ShieldAlert className="size-8 text-amber-400" />
          <h1 className="mt-4 text-xl font-bold">KDS não liberado para este usuário</h1>
          <p className="mt-2 text-sm text-slate-400">A sessão é válida, mas sua identidade não possui produção.visualizar.</p>
          <Button asChild className="mt-5 w-full">
            <Link href="/"><ArrowLeft />Voltar ao dashboard</Link>
          </Button>
        </div>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-background p-3 text-slate-100 sm:p-4 lg:p-6">
      <div className="mx-auto flex min-h-[calc(100vh-2rem)] max-w-[1900px] flex-col gap-4">
        <header className="rounded-2xl border border-slate-800 bg-card p-4">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex min-w-0 items-center gap-3">
              <div className="flex size-12 shrink-0 items-center justify-center rounded-xl bg-[#2563eb] text-white"><ChefHat className="size-6" /></div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="text-xl font-black tracking-tight text-white sm:text-2xl">Cozinha (KDS)</h1>
                  <Badge className={kds.degradado ? "border border-[#f59e0b]/40 bg-[#f59e0b]/10 text-[#fcd34d]" : "border border-[#10b981]/30 bg-[#10b981]/10 text-[#6ee7b7]"}>
                    {kds.degradado ? <WifiOff /> : <Wifi />}
                    {kds.degradado ? "Degradado" : ready ? "Sessão única" : "Conectando"}
                  </Badge>
                </div>
                <p className="mt-1 truncate text-sm text-slate-400">
                  {productionTickets.length} ticket(s) na cozinha · {lateCount} atrasado(s) · {readyTickets.length} pronto(s) aguardando retirada
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <Button type="button" variant="outline" className="h-11 rounded-xl border-slate-700 bg-card text-slate-100 hover:bg-secondary" onClick={() => void refreshQueue()} disabled={refreshing || !ready}>
                <RefreshCw className={refreshing ? "animate-spin" : ""} /><span className="hidden sm:inline">Atualizar</span>
              </Button>
              <Button asChild variant="ghost" className="h-11 rounded-xl text-slate-300 hover:bg-secondary hover:text-white"><Link href="/"><ArrowLeft /><span className="hidden sm:inline">Dashboard</span></Link></Button>
            </div>
          </div>

          <div className="mt-4 flex gap-2 overflow-x-auto pb-1">
            <Button type="button" aria-pressed={kds.setorId === null} onClick={() => void selectSector(null)} disabled={!ready} className={`h-11 shrink-0 rounded-full px-5 font-bold ${kds.setorId === null ? "bg-[#2563eb] text-white" : "border border-slate-700 bg-card text-slate-300 hover:bg-secondary"}`}>
              Todas · {sectorCount(null)}
            </Button>
            {kds.setores.filter((sector) => sector.ativo).map((sector) => (
              <Button key={sector.setor_id} type="button" aria-pressed={kds.setorId === sector.setor_id} onClick={() => void selectSector(sector.setor_id)} disabled={!ready} className={`h-11 shrink-0 rounded-full px-5 font-bold ${kds.setorId === sector.setor_id ? "bg-[#2563eb] text-white" : "border border-slate-700 bg-card text-slate-300 hover:bg-secondary"}`}>
                {sector.nome} · {sectorCount(sector.setor_id)}
              </Button>
            ))}
          </div>
        </header>

        {kds.somenteLeitura || kds.degradado ? (
          <div className="flex items-center gap-3 rounded-xl border border-[#f59e0b]/40 bg-[#f59e0b]/10 px-4 py-3 text-sm font-semibold text-[#fcd34d]"><WifiOff className="size-5 shrink-0" /><span>{kds.motivoDegradacao ?? "KDS em modo degradado. Comandos permanecem bloqueados enquanto a fila estiver somente leitura."}</span></div>
        ) : null}
        {error ? <div className="rounded-xl border border-[#ef4444]/40 bg-[#ef4444]/10 px-4 py-3 text-sm font-semibold text-[#fca5a5]">{error}</div> : null}

        <KDSRoutingPanel
          sectors={kds.setores}
          onRouted={async () => {
            await refreshQueue(true);
          }}
        />

        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-2xl border border-slate-800 bg-card px-4 py-3">
          <b className="text-sm text-slate-200">A preparar{kds.setorId ? ` em ${kds.setores.find((sector) => sector.setor_id === kds.setorId)?.nome ?? "esta estação"}` : ""}:</b>
          {toPrepare.length ? (
            toPrepare.map(([name, quantity]) => (
              <span key={name} className="text-sm text-slate-200">
                <b className="text-blue-300 tabular-nums">{quantity}×</b> {name}
              </span>
            ))
          ) : (
            <span className="text-sm text-slate-500">nada nesta estação agora</span>
          )}
        </div>

        <div className="grid gap-4 [grid-template-columns:repeat(auto-fit,minmax(320px,1fr))]">
          {columns.map(({ sector, tickets }) => (
            <section key={sector.setor_id} className="min-w-0 rounded-2xl border border-slate-800 bg-secondary/60 p-3">
              <div className="mb-3 flex items-center justify-between gap-2 px-1">
                <div><div className="flex items-center gap-2"><CircleDot className="size-4 text-[#2563eb]" /><h2 className="font-black text-white">{sector.nome}</h2></div><p className="mt-1 text-xs text-slate-500">{sector.codigo} · SLA {sector.sla_segundos ? `${Math.round(sector.sla_segundos / 60)} min` : "operacional"}</p></div>
                <Badge className="bg-slate-800 text-slate-200 hover:bg-slate-800">{tickets.length}</Badge>
              </div>
              <div className="space-y-3">
                {tickets.map((ticket) => <KDSTicketCard key={ticket.producao_id} ticket={ticket} readOnly={kds.somenteLeitura} busy={busyTicket === ticket.producao_id} onTransition={(current, destino) => void handleTransition(current, destino)} />)}
                {tickets.length === 0 ? <div className="flex min-h-32 items-center justify-center rounded-xl border border-dashed border-slate-700 p-5 text-center text-sm font-medium text-slate-500">{ready ? "Nenhum ticket ativo nesta estação." : "Validando sessão e fila da cozinha…"}</div> : null}
              </div>
            </section>
          ))}
        </div>

        <section className="rounded-2xl border border-slate-800 bg-card p-4" aria-label="Prontos aguardando retirada">
          <h2 className="mb-2 text-sm font-black text-white">Prontos aguardando retirada ({readyTickets.length})</h2>
          {readyTickets.length ? (
            <ul className="divide-y divide-slate-800">
              {readyTickets.map((ticket) => (
                <li key={ticket.producao_id} className="flex flex-wrap items-center gap-3 py-2">
                  <b className="text-white">{kdsOrderLabel(ticket.pedido_id)}</b>
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-400">
                    {ticket.setor_nome} · {ticket.itens.map((item) => `${item.quantidade}× ${item.nome}`).join(" · ")}
                  </span>
                  <Button
                    type="button"
                    className="h-10 rounded-xl bg-blue-500/15 font-bold text-blue-300 hover:bg-blue-500/25"
                    disabled={kds.somenteLeitura || busyTicket === ticket.producao_id}
                    onClick={() => void handleTransition(ticket, "retirada")}
                  >
                    Confirmar retirada
                  </Button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-slate-500">Nenhum pedido pronto agora.</p>
          )}
        </section>
      </div>
    </main>
  );
}
