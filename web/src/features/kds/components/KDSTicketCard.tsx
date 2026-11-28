"use client";

import {
  CheckCircle2,
  Hand,
  Loader2,
  Play,
  RotateCcw,
  UtensilsCrossed,
} from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import type {
  KdsDestination,
  KdsTicket,
} from "@/features/kds/services/kds-api";

interface KDSTicketCardProps {
  ticket: KdsTicket;
  readOnly: boolean;
  busy: boolean;
  onTransition: (ticket: KdsTicket, destino: KdsDestination) => void;
}

function statusLabel(status: string): string {
  const labels: Record<string, string> = {
    aguardando: "Aguardando",
    aceita: "Aceito",
    em_preparo: "Em preparo",
    pausada: "Pausado",
    pronta: "Pronto",
    retirada: "Retirado",
    cancelada: "Cancelado",
  };
  return labels[status] ?? status;
}

function nextAction(status: string): {
  destino: KdsDestination;
  label: string;
  icon: typeof Play;
  className: string;
} | null {
  if (status === "aguardando") {
    return {
      destino: "aceita",
      label: "Aceitar ticket",
      icon: Hand,
      className: "bg-[#2563eb] hover:bg-blue-500 text-white",
    };
  }
  if (status === "aceita") {
    return {
      destino: "em_preparo",
      label: "Iniciar preparo",
      icon: Play,
      className: "bg-[#2563eb] hover:bg-blue-500 text-white",
    };
  }
  if (status === "pausada") {
    return {
      destino: "em_preparo",
      label: "Retomar preparo",
      icon: RotateCcw,
      className: "bg-[#2563eb] hover:bg-blue-500 text-white",
    };
  }
  if (status === "em_preparo") {
    return {
      destino: "pronta",
      label: "Marcar pronto",
      icon: CheckCircle2,
      className: "bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25",
    };
  }
  if (status === "pronta") {
    return {
      destino: "retirada",
      label: "Confirmar retirada",
      icon: UtensilsCrossed,
      className: "bg-blue-500/15 text-blue-300 hover:bg-blue-500/25",
    };
  }
  return null;
}

function formatElapsed(totalSeconds: number): string {
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

/** Pedido curto para leitura rápida na cozinha (ex.: "#4f2a91"). */
export function kdsOrderLabel(pedidoId: string): string {
  const clean = pedidoId.replace(/^pedido[-_]?/i, "");
  return `#${clean.length <= 8 ? clean : clean.slice(-6)}`;
}

export function isKdsTicketLate(ticket: KdsTicket, elapsedSeconds: number): boolean {
  if (ticket.sla.estado === "estourado") return true;
  if (ticket.sla.estado === "sem_sla") return elapsedSeconds > 25 * 60;
  return false;
}

export function KDSTicketCard({
  ticket,
  readOnly,
  busy,
  onTransition,
}: KDSTicketCardProps) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const createdAt = new Date(ticket.criado_em).getTime();
  const elapsedSeconds = Math.max(0, Math.floor((now - createdAt) / 1000));
  const late = isKdsTicketLate(ticket, elapsedSeconds);
  const attention = !late && ticket.sla.estado === "atencao";
  const action = nextAction(ticket.status);
  const ActionIcon = action?.icon;

  return (
    <article
      className={[
        "flex flex-col overflow-hidden rounded-2xl border bg-card text-slate-100",
        late
          ? "border-[#ef4444] shadow-[inset_5px_0_0_#ef4444] bg-[linear-gradient(90deg,rgba(239,68,68,0.12),transparent_45%)]"
          : "border-slate-800",
      ].join(" ")}
      aria-label={`Pedido ${kdsOrderLabel(ticket.pedido_id)} — ${statusLabel(ticket.status)}${late ? ", atrasado" : ""}`}
    >
      <header className="flex items-start justify-between gap-3 bg-secondary px-4 py-3">
        <div className="min-w-0">
          <h3 className="truncate text-lg font-black tracking-tight text-white" title={ticket.pedido_id}>
            {kdsOrderLabel(ticket.pedido_id)}
          </h3>
          <p className="truncate text-xs text-slate-400">
            {ticket.setor_nome}
            {ticket.prioridade > 0 ? ` · prioridade ${ticket.prioridade}` : ""}
          </p>
        </div>
        <div className="shrink-0 text-right">
          <p
            className={[
              "font-mono text-2xl font-black tabular-nums",
              late ? "text-red-300" : attention ? "text-amber-300" : "text-white",
            ].join(" ")}
          >
            {formatElapsed(elapsedSeconds)}
          </p>
          <p className="text-xs text-slate-400">{late ? "atrasado" : statusLabel(ticket.status).toLowerCase()}</p>
        </div>
      </header>

      <div className="flex-1 space-y-2 px-4 py-3">
        {ticket.itens.map((item) => (
          <div key={item.pedido_item_id}>
            <p className="text-base font-semibold leading-snug text-white">
              <span className="mr-1.5 font-black text-blue-300 tabular-nums">{item.quantidade}×</span>
              {item.nome}
            </p>
            {item.observacoes ? (
              <p className="mt-0.5 text-sm font-bold text-amber-300">{item.observacoes}</p>
            ) : null}
          </div>
        ))}
      </div>

      <div className="px-4 pb-4">
        {action && ActionIcon ? (
          <Button
            type="button"
            className={`h-12 w-full rounded-xl text-base font-black ${action.className}`}
            disabled={readOnly || busy}
            onClick={() => onTransition(ticket, action.destino)}
          >
            {busy ? <Loader2 className="animate-spin" /> : <ActionIcon />}
            {busy ? "Atualizando..." : action.label}
          </Button>
        ) : (
          <p className="rounded-xl border border-slate-800 px-3 py-3 text-center text-sm font-semibold text-slate-400">
            Nenhuma ação disponível
          </p>
        )}
      </div>
    </article>
  );
}
