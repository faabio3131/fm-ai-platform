"use client";

import { ArrowDownToLine, ArrowUpFromLine, Lock, LockOpen, RefreshCw, Wallet } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/features/auth/store/auth-store";
import {
  abrirTurno,
  CaixaApiError,
  fecharTurno,
  obterSituacaoCaixa,
  registrarMovimento,
  type CaixaSituacao,
  type CaixaTurno,
} from "@/features/caixa/services/caixa-api";

const ERRORS: Record<string, string> = {
  "caixa.turno_ja_aberto": "Já existe um caixa aberto nesta unidade.",
  "caixa.turno_nao_aberto": "Não há caixa aberto nesta unidade.",
  "caixa.sangria_maior_que_saldo": "A sangria é maior que o dinheiro que deveria estar na gaveta.",
  "caixa.versao_divergente": "O caixa mudou em outro terminal. A tela foi atualizada; confira antes de fechar.",
  "caixa.fundo_troco_invalido": "Informe um fundo de troco válido.",
  "caixa.valor_invalido": "Informe um valor maior que zero.",
  "caixa.valor_contado_invalido": "Informe o valor contado na gaveta.",
  "seguranca.permissao_insuficiente": "Seu perfil não tem permissão para esta ação do caixa.",
};

function brl(value: string | number | null | undefined): string {
  const amount = Number(value ?? 0);
  return amount.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

function toAmount(input: string): string {
  const clean = input.trim().replace(/\s/g, "").replace(/\.(?=\d{3}(\D|$))/g, "").replace(",", ".");
  return clean;
}

function time(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function errorText(caught: unknown, fallback: string): string {
  if (caught instanceof CaixaApiError && caught.code && ERRORS[caught.code]) return ERRORS[caught.code];
  return caught instanceof Error ? `${fallback} (${caught.message})` : fallback;
}

function Line({ label, value, tone = "" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex items-center justify-between gap-3 border-t border-slate-800 py-2.5 first:border-t-0">
      <span className="text-sm text-slate-300">{label}</span>
      <span className={`font-semibold tabular-nums ${tone}`}>{value}</span>
    </div>
  );
}

function Summary({ turno }: { turno: CaixaTurno }) {
  return (
    <div>
      <Line label="Fundo de troco" value={brl(turno.fundo_troco)} />
      <Line label="Vendas em dinheiro no turno (já sem o troco)" value={`+ ${brl(turno.dinheiro_vendas)}`} />
      <Line label="Suprimentos" value={`+ ${brl(turno.suprimentos)}`} />
      <Line label="Sangrias" value={`− ${brl(turno.sangrias)}`} tone="text-red-300" />
      <div className="mt-1 flex items-center justify-between gap-3 border-t border-slate-700 pt-3">
        <b className="text-white">Deve estar na gaveta</b>
        <b className="text-xl tabular-nums text-white">{brl(turno.esperado)}</b>
      </div>
    </div>
  );
}

/** Caixa do turno: abertura com fundo de troco, sangria/suprimento e fechamento conferido. */
export function CaixaTurnoWorkspace() {
  const auth = useAuthStore();
  const canView = ["caixa.abrir", "caixa.fechar", "financeiro.visualizar"].some((permission) =>
    auth.permissions.includes(permission),
  );
  const canOpen = auth.permissions.includes("caixa.abrir");
  const canClose = auth.permissions.includes("caixa.fechar");
  const [situacao, setSituacao] = useState<CaixaSituacao | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [fundo, setFundo] = useState("200");
  const [movValor, setMovValor] = useState("");
  const [movMotivo, setMovMotivo] = useState("");
  const [contado, setContado] = useState("");
  const [observacao, setObservacao] = useState("");
  // Uma chave por intenção: reenviar após falha de rede não duplica a operação.
  const openKey = useRef<string>("");
  const movKey = useRef<string>("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setSituacao(await obterSituacaoCaixa());
      setError(null);
    } catch (caught) {
      setError(errorText(caught, "Não foi possível carregar o caixa."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (auth.status !== "authenticated" || !auth.unitId || !canView) return;
    const timeout = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timeout);
  }, [auth.status, auth.unitId, canView, load]);

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (caught) {
      setError(errorText(caught, "A operação não foi concluída."));
      if (caught instanceof CaixaApiError && caught.code === "caixa.versao_divergente") await load();
    } finally {
      setBusy(false);
    }
  }

  if (auth.status !== "authenticated") return <main className="p-8 text-slate-300">Aguardando autenticação...</main>;
  if (!canView) return <main className="p-8 text-slate-300">Seu perfil não tem acesso ao caixa do turno.</main>;

  const aberto = situacao?.turno_aberto ?? null;
  const ultimo = situacao?.ultimo_fechado ?? null;
  const contadoNum = Number(toAmount(contado));
  const diferenca = aberto && contado.trim() && Number.isFinite(contadoNum) ? contadoNum - Number(aberto.esperado) : null;

  return (
    <main className="min-h-full bg-background px-4 py-7 text-slate-100 sm:px-8">
      <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="mb-1 text-xs font-semibold uppercase tracking-[0.2em] text-blue-300">Kordena · Operação</p>
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">Caixa do turno</h1>
          <p className="mt-2 text-sm text-slate-400">
            Dinheiro da gaveta calculado pelos pagamentos em dinheiro confirmados no turno. Não substitui a contabilidade.
          </p>
        </div>
        <Button variant="outline" className="border-slate-700 bg-card" onClick={() => void load()} disabled={loading || busy}>
          <RefreshCw className={loading ? "animate-spin" : ""} /> Atualizar
        </Button>
      </header>

      {error ? <div role="alert" className="mb-4 rounded-xl border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-red-200">{error}</div> : null}
      {notice ? <div role="status" className="mb-4 rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-200">{notice}</div> : null}

      {!situacao ? (
        <p className="text-sm text-slate-400">{loading ? "Carregando caixa…" : ""}</p>
      ) : !aberto ? (
        <section className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-2xl border border-slate-800 bg-card p-5">
            <h2 className="flex items-center gap-2 font-semibold text-blue-300"><LockOpen className="size-5" /> Abrir caixa</h2>
            {canOpen ? (
              <form
                className="mt-4 space-y-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void run(async () => {
                    if (!openKey.current) openKey.current = crypto.randomUUID();
                    await abrirTurno(toAmount(fundo), openKey.current);
                    openKey.current = "";
                    setNotice("Caixa aberto.");
                    await load();
                  });
                }}
              >
                <label className="block text-sm text-slate-300">
                  Fundo de troco (R$)
                  <input inputMode="decimal" value={fundo} onChange={(event) => setFundo(event.target.value)} className="mt-1 h-11 w-full rounded-xl border border-slate-700 bg-secondary px-3 text-base text-white" />
                </label>
                <Button type="submit" className="h-11 w-full" disabled={busy || !fundo.trim()}>
                  <Wallet /> Abrir caixa do turno
                </Button>
              </form>
            ) : (
              <p className="mt-3 text-sm text-slate-400">Seu perfil pode consultar, mas não abrir o caixa.</p>
            )}
          </div>
          {ultimo ? (
            <div className="rounded-2xl border border-slate-800 bg-card p-5">
              <h2 className="font-semibold text-blue-300">Último fechamento · {time(ultimo.fechado_em)}</h2>
              <div className="mt-3"><Summary turno={ultimo} /></div>
              <Line label="Contado na gaveta" value={brl(ultimo.contado)} />
              <Line
                label="Diferença"
                value={Number(ultimo.diferenca) === 0 ? "Caixa conferiu" : `${Number(ultimo.diferenca) > 0 ? "Sobra" : "Falta"} ${brl(Math.abs(Number(ultimo.diferenca)))}`}
                tone={Number(ultimo.diferenca) === 0 ? "text-emerald-300" : "text-red-300"}
              />
              {ultimo.observacao ? <p className="mt-2 text-sm text-slate-400">{ultimo.observacao}</p> : null}
            </div>
          ) : null}
        </section>
      ) : (
        <section className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-2xl border border-slate-800 bg-card p-5">
            <h2 className="font-semibold text-blue-300">Caixa aberto desde {time(aberto.aberto_em)}</h2>
            <div className="mt-3"><Summary turno={aberto} /></div>
            {aberto.movimentos.length ? (
              <div className="mt-4">
                <p className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-400">Movimentos</p>
                <ul className="mt-2 space-y-1 text-sm">
                  {aberto.movimentos.map((movimento) => (
                    <li key={movimento.movimento_id} className="flex justify-between gap-3">
                      <span className="text-slate-300">{time(movimento.criado_em)} · {movimento.tipo === "sangria" ? "Sangria" : "Suprimento"} · {movimento.motivo}</span>
                      <b className={movimento.tipo === "sangria" ? "text-red-300" : "text-emerald-300"}>{movimento.tipo === "sangria" ? "−" : "+"} {brl(movimento.valor)}</b>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>

          <div className="space-y-4">
            <div className="rounded-2xl border border-slate-800 bg-card p-5">
              <h2 className="font-semibold text-blue-300">Sangria ou suprimento</h2>
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                <label className="text-sm text-slate-300">
                  Valor (R$)
                  <input inputMode="decimal" value={movValor} onChange={(event) => { setMovValor(event.target.value); movKey.current = ""; }} className="mt-1 h-11 w-full rounded-xl border border-slate-700 bg-secondary px-3 text-base text-white" />
                </label>
                <label className="text-sm text-slate-300">
                  Motivo
                  <input value={movMotivo} maxLength={240} placeholder="Ex.: cofre, reforço de troco" onChange={(event) => setMovMotivo(event.target.value)} className="mt-1 h-11 w-full rounded-xl border border-slate-700 bg-secondary px-3 text-base text-white" />
                </label>
              </div>
              <div className="mt-3 grid gap-2 sm:grid-cols-2">
                <Button
                  type="button"
                  variant="outline"
                  className="h-11 border-slate-700"
                  disabled={busy || !canClose || !movValor.trim()}
                  onClick={() => void run(async () => {
                    if (!movKey.current) movKey.current = crypto.randomUUID();
                    await registrarMovimento("sangria", toAmount(movValor), movMotivo, movKey.current);
                    movKey.current = "";
                    setMovValor("");
                    setMovMotivo("");
                    setNotice("Sangria registrada.");
                    await load();
                  })}
                >
                  <ArrowUpFromLine /> Registrar sangria
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  className="h-11 border-slate-700"
                  disabled={busy || !canOpen || !movValor.trim()}
                  onClick={() => void run(async () => {
                    if (!movKey.current) movKey.current = crypto.randomUUID();
                    await registrarMovimento("suprimento", toAmount(movValor), movMotivo, movKey.current);
                    movKey.current = "";
                    setMovValor("");
                    setMovMotivo("");
                    setNotice("Suprimento registrado.");
                    await load();
                  })}
                >
                  <ArrowDownToLine /> Registrar suprimento
                </Button>
              </div>
            </div>

            <div className="rounded-2xl border border-slate-800 bg-card p-5">
              <h2 className="flex items-center gap-2 font-semibold text-blue-300"><Lock className="size-5" /> Fechar caixa</h2>
              <label className="mt-3 block text-sm text-slate-300">
                Contado na gaveta (R$)
                <input inputMode="decimal" value={contado} onChange={(event) => setContado(event.target.value)} className="mt-1 h-11 w-full rounded-xl border border-slate-700 bg-secondary px-3 text-base text-white" />
              </label>
              <p className={`mt-2 text-sm font-semibold ${diferenca === null ? "text-slate-400" : Math.abs(diferenca) < 0.005 ? "text-emerald-300" : "text-red-300"}`}>
                {diferenca === null ? "Conte o dinheiro e digite o valor." : Math.abs(diferenca) < 0.005 ? "Caixa confere." : `${diferenca > 0 ? "Sobra" : "Falta"} ${brl(Math.abs(diferenca))}`}
              </p>
              <label className="mt-3 block text-sm text-slate-300">
                Observação (opcional)
                <input value={observacao} maxLength={500} onChange={(event) => setObservacao(event.target.value)} className="mt-1 h-11 w-full rounded-xl border border-slate-700 bg-secondary px-3 text-base text-white" />
              </label>
              <Button
                type="button"
                className="mt-3 h-11 w-full"
                disabled={busy || !canClose || !contado.trim()}
                onClick={() => void run(async () => {
                  const closed = await fecharTurno(toAmount(contado), aberto.versao, observacao);
                  setContado("");
                  setObservacao("");
                  const gap = Number(closed.diferenca);
                  setNotice(gap === 0 ? "Caixa fechado e conferido." : `Caixa fechado: ${gap > 0 ? "sobra" : "falta"} de ${brl(Math.abs(gap))}.`);
                  await load();
                })}
              >
                <Lock /> Fechar caixa
              </Button>
              {!canClose ? <p className="mt-2 text-xs text-slate-400">Seu perfil não pode registrar sangria nem fechar o caixa.</p> : null}
            </div>
          </div>
        </section>
      )}
    </main>
  );
}
