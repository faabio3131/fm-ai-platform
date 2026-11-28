"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import {
  BrainCircuit,
  CalendarClock,
  LoaderCircle,
  PackagePlus,
  RefreshCw,
  ScanLine,
  Trash2,
  Warehouse,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import { EntradaNFePanel } from "@/features/backoffice/estoque/components/EntradaNFePanel";
import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/features/auth/store/auth-store";
import {
  aplicarLeituraEstoque,
  type LeituraEstoqueItem,
  aplicarLeituraVisualEstoque,
  criarInsumo,
  executarForecastingAlertas,
  excluirInsumo,
  EstoqueApiError,
  listarEstoque,
  type EstoqueInsumo,
} from "@/features/backoffice/estoque/services/estoque-api";

const UNIDADES = ["kg", "g", "L", "ml", "un", "cx", "fatias"] as const;

function mensagemErro(error: unknown): string {
  if (error instanceof EstoqueApiError) {
    if (error.status === 401) return "Sua sessão não está mais válida.";
    if (error.status === 403) return "Seu perfil ou autorização administrativa não permite esta ação.";
    if (error.code === "estoque.ia_sem_rota_homologada") return "Leitura por IA indisponível: não há rota documental homologada no Command.";
    if (error.code === "estoque.ia_temporariamente_indisponivel") return "Provedor de IA temporariamente indisponível. Tente novamente mais tarde.";
    if (error.code === "estoque.ia_provider_rejeitou") return "O provedor de IA rejeitou a solicitação. A configuração deve ser verificada no Command.";
    if (error.code === "estoque.leitura_visual_falhou") return "A IA não conseguiu interpretar o documento. Confira a integração de IA no Command ou tente outro arquivo.";
    if (error.code === "estoque.documento_nao_processavel") return "Documento não processável. PDFs devem conter texto selecionável; arquivos digitalizados precisam de OCR.";
    if (error.status === 415) return "Formato ou conteúdo inválido. Use JPG, PNG, WebP ou PDF.";
    if (error.status === 413) return "Arquivo acima do limite de 10 MB.";
    if (error.code === "estoque.escopo_indisponivel") {
      return "A unidade ativa ainda não possui almoxarifado legado vinculado.";
    }
    if (error.code === "estoque.integridade_impede_operacao") {
      return "Este insumo possui vínculos que impedem a exclusão.";
    }
  }
  return "Não foi possível concluir a operação de estoque.";
}

function moeda(valor: number): string {
  return new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
  }).format(valor);
}

function data(valor: string | null): string {
  if (!valor) return "N/A";
  return new Intl.DateTimeFormat("pt-BR", { timeZone: "UTC" }).format(
    new Date(valor),
  );
}

export function EstoqueWorkspace() {
  const auth = useAuthStore();
  const pathname = usePathname();
  const adminSurface = pathname.startsWith("/admin/");
  const canAdminister =
    adminSurface &&
    auth.permissions.includes("admin.acessar") &&
    auth.permissions.includes("estoque.ajustar");
  const [itens, setItens] = useState<EstoqueInsumo[]>([]);
  const [valorTotal, setValorTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [erro, setErro] = useState<string | null>(null);
  const [aviso, setAviso] = useState<string | null>(null);
  const [resultadoForecasting, setResultadoForecasting] = useState<string | null>(null);
  const [arquivoLeituraVisual, setArquivoLeituraVisual] = useState<File | null>(null);
  const [itensLeituraVisual, setItensLeituraVisual] = useState<LeituraEstoqueItem[] | null>(null);

  const carregar = useCallback(async () => {
    setLoading(true);
    setErro(null);
    try {
      const resumo = await listarEstoque();
      setItens(resumo.itens);
      setValorTotal(resumo.valor_total);
    } catch (error) {
      setErro(mensagemErro(error));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (auth.status !== "authenticated" || !auth.unitId) return;
    const timeoutId = window.setTimeout(() => void carregar(), 0);
    return () => window.clearTimeout(timeoutId);
  }, [auth.status, auth.unitId, carregar]);

  const reposicao = useMemo(
    () => itens.filter((item) => item.status_estoque === "reposicao").length,
    [itens],
  );
  const validadeAtencao = useMemo(
    () =>
      itens.filter(
        (item) =>
          !item.status_validade.toLocaleLowerCase("pt-BR").includes("segura") &&
          !item.status_validade.toLocaleLowerCase("pt-BR").includes("sem validade"),
      ).length,
    [itens],
  );

  async function operar(acao: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setErro(null);
    setAviso(null);
    try {
      await acao();
      await carregar();
    } catch (error) {
      setErro(mensagemErro(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="min-h-screen bg-slate-950 p-4 text-slate-100 sm:p-6 lg:p-8">
      <div className="mx-auto max-w-[1500px] space-y-6">
        <header className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
          <div>
            <p className="text-xs font-bold uppercase tracking-[0.16em] text-blue-300">
              {adminSurface ? "Retaguarda · Unidade ativa" : "Operação · Consulta"}
            </p>
            <h1 className="mt-2 text-3xl font-black tracking-tight">Estoque e Validades</h1>
            <p className="mt-2 max-w-3xl text-sm text-slate-400">
              {adminSurface ? "Almoxarifado, saldo, custo, mínimo e validade conforme a operação original do Kordena." : "Consulta operacional de saldos, mínimos, reposição e validades da unidade ativa."}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => void carregar()} disabled={loading || busy}>
              <RefreshCw className={loading ? "animate-spin" : ""} /> Atualizar
            </Button>
            {!adminSurface && auth.permissions.includes("admin.acessar") ? (
              <Button asChild variant="outline"><Link href="/admin/estoque">Abrir gestão protegida</Link></Button>
            ) : null}
          </div>
        </header>

        <section className="grid gap-3 md:grid-cols-4">
          <Metric label="Insumos" value={String(itens.length)} />
          {canAdminister ? <Metric label="Valor em estoque" value={moeda(valorTotal)} /> : <Metric label="Itens OK" value={String(itens.filter((item) => item.status_estoque === "ok").length)} />}
          <Metric label="Reposição" value={String(reposicao)} attention={reposicao > 0} />
          <Metric
            label="Validade em atenção"
            value={String(validadeAtencao)}
            attention={validadeAtencao > 0}
          />
        </section>

        {erro ? (
          <div className="rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-200">
            {erro}
          </div>
        ) : null}
        {aviso ? (
          <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-200">
            {aviso}
          </div>
        ) : null}

        {canAdminister ? (
          <>
          <section className="rounded-2xl border border-violet-400/20 bg-violet-500/5 p-5">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="flex items-center gap-2 font-bold text-white">
                <BrainCircuit className="size-5 text-violet-300" /> Forecasting preditivo e alertas
              </h2>
              <p className="mt-1 text-sm text-slate-400">
                Analise estoque e validades e dispare os alertas configurados da unidade.
              </p>
            </div>
            <Button
              type="button"
              disabled={busy}
              onClick={() => void operar(async () => {
                const resultado = await executarForecastingAlertas();
                setResultadoForecasting(resultado.mensagem);
              })}
            >
              {busy ? <LoaderCircle className="animate-spin" /> : <BrainCircuit />}
              Executar varredura agora
            </Button>
          </div>
          {resultadoForecasting ? (
            <p className="mt-4 rounded-xl border border-violet-300/20 bg-slate-950/50 p-3 text-sm text-slate-200">
              {resultadoForecasting}
            </p>
          ) : null}
        </section>

        <section className="rounded-2xl border border-sky-400/20 bg-sky-500/5 p-5">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
            <label className="block flex-1 text-xs font-semibold text-slate-400">
              <span className="flex items-center gap-2 text-base font-bold text-white">
                <ScanLine className="size-5 text-sky-300" /> Leitor de nota fiscal ou rótulo
              </span>
              <span className="mt-1 block text-sm font-normal text-slate-400">
                Envie imagem JPG, PNG ou WebP, ou PDF com texto selecionável (até 10 MB). Confira os dados antes de gravar.
              </span>
              <input
                type="file"
                accept="image/jpeg,image/png,image/webp,application/pdf"
                onChange={(event) => { setArquivoLeituraVisual(event.target.files?.[0] ?? null); setItensLeituraVisual(null); }}
                className="mt-3 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-300 file:mr-3 file:rounded-md file:border-0 file:bg-sky-500/20 file:px-3 file:py-1 file:text-sky-200"
              />
            </label>
            <Button
              type="button"
              disabled={busy || !arquivoLeituraVisual}
              onClick={() => void operar(async () => {
                if (!arquivoLeituraVisual) return;
                const resultado = await aplicarLeituraVisualEstoque(arquivoLeituraVisual);
                setItensLeituraVisual(resultado.itens_lidos as LeituraEstoqueItem[]);
                setAviso("Prévia extraída. Nenhum insumo foi gravado. Confira antes de confirmar.");
              })}
            >
              {busy ? <LoaderCircle className="animate-spin" /> : <ScanLine />}
              Processar leitura com IA
            </Button>
          </div>
          {itensLeituraVisual !== null ? (
            <div className="mt-4 space-y-3" aria-label="Revisão dos insumos extraídos">
              <p className="text-xs text-amber-200">
                Prévia sem gravação. Confira cada campo: a IA pode interpretar quantidades ou validades incorretamente.
              </p>
              {itensLeituraVisual.length === 0 ? (
                <p className="text-sm text-slate-300">Nenhum insumo válido encontrado neste arquivo.</p>
              ) : null}
              {itensLeituraVisual.map((item, index) => (
                <div key={index} className="grid gap-2 rounded-xl border border-white/10 bg-slate-950/60 p-3 sm:grid-cols-2 lg:grid-cols-5">
                  <label className="text-xs text-slate-300 lg:col-span-2">
                    Nome
                    <input value={item.nome} maxLength={240}
                      onChange={(event) => setItensLeituraVisual((current) => current?.map((entry, at) => at === index ? { ...entry, nome: event.target.value } : entry) ?? null)}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white" />
                  </label>
                  <label className="text-xs text-slate-300">
                    Quantidade
                    <input type="number" min="0.001" step="any" value={item.quantidade}
                      onChange={(event) => setItensLeituraVisual((current) => current?.map((entry, at) => at === index ? { ...entry, quantidade: Number(event.target.value) } : entry) ?? null)}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white" />
                  </label>
                  <label className="text-xs text-slate-300">
                    Unidade
                    <select value={item.unidade} onChange={(event) => setItensLeituraVisual((current) => current?.map((entry, at) => at === index ? { ...entry, unidade: event.target.value } : entry) ?? null)}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white">
                      {UNIDADES.map((unit) => <option key={unit} value={unit}>{unit}</option>)}
                    </select>
                  </label>
                  <label className="text-xs text-slate-300">
                    Validade
                    <input type="date" value={item.data_validade ?? ""}
                      onChange={(event) => setItensLeituraVisual((current) => current?.map((entry, at) => at === index ? { ...entry, data_validade: event.target.value || null } : entry) ?? null)}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white" />
                  </label>
                  <button type="button" onClick={() => setItensLeituraVisual((current) => current?.filter((_, at) => at !== index) ?? null)}
                    className="w-fit text-xs text-rose-300 hover:text-rose-200">Remover item</button>
                </div>
              ))}
            </div>
          ) : null}
          {itensLeituraVisual?.length ? (
            <Button type="button" className="mt-3" disabled={busy || itensLeituraVisual.some((item) => !item.nome.trim() || !Number.isFinite(item.quantidade) || item.quantidade <= 0 || !UNIDADES.includes(item.unidade as typeof UNIDADES[number]))}
              onClick={() => void operar(async () => {
                const resultado = await aplicarLeituraEstoque(itensLeituraVisual);
                setAviso(`${resultado.processados} insumos confirmados e salvos.`);
                setItensLeituraVisual(null);
                setArquivoLeituraVisual(null);
              })}>
              Confirmar e salvar {itensLeituraVisual.length} insumo(s)
            </Button>
          ) : null}
        </section>

          <EntradaNFePanel
            insumos={itens}
            busy={busy}
            onBusy={setBusy}
            onDone={async (message) => {
              setAviso(message);
              await carregar();
            }}
          />
          </>
        ) : (
          <div className="rounded-2xl border border-emerald-300/15 bg-emerald-400/[0.05] px-4 py-3 text-sm text-emerald-100">Visualização operacional ativa. Entradas, exclusões, forecasting e leitura por IA permanecem protegidos por autorização administrativa.</div>
        )}

        <section className={canAdminister ? "grid gap-6 xl:grid-cols-[minmax(0,1.7fr)_minmax(340px,1fr)]" : "grid gap-6"}>
          <div className="overflow-hidden rounded-2xl border border-slate-800 bg-slate-900/60">
            <div className="flex items-center gap-2 border-b border-slate-800 px-4 py-3">
              <Warehouse className="size-5 text-blue-400" />
              <h2 className="font-bold">Status do almoxarifado</h2>
            </div>
            {loading ? (
              <div className="flex min-h-64 items-center justify-center gap-2 text-sm text-slate-400">
                <LoaderCircle className="size-5 animate-spin" /> Carregando estoque…
              </div>
            ) : itens.length === 0 ? (
              <div className="flex min-h-64 items-center justify-center text-sm text-slate-400">
                Nenhum insumo cadastrado nesta unidade.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[920px] text-left text-sm">
                  <thead className="bg-slate-950/70 text-xs uppercase tracking-wide text-slate-500">
                    <tr>
                      <th className="px-4 py-3">Insumo</th>
                      <th className="px-4 py-3">Saldo / mínimo</th>
                      {canAdminister ? <th className="px-4 py-3">Custo / total</th> : null}
                      <th className="px-4 py-3">Validade</th>
                      <th className="px-4 py-3">Status</th>
                      {canAdminister ? <th className="px-4 py-3 text-right">Ação</th> : null}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800">
                    {itens.map((item) => (
                      <tr key={item.id} className="text-slate-300">
                        <td className="px-4 py-3 font-semibold text-white">{item.nome}</td>
                        <td className="px-4 py-3 tabular-nums">
                          {item.saldo_atual} {item.unidade_medida}
                          <span className="block text-xs text-slate-500">
                            mínimo {item.estoque_minimo} {item.unidade_medida}
                          </span>
                        </td>
                        {canAdminister ? (
                          <td className="px-4 py-3 tabular-nums">
                            {moeda(item.custo_unitario)}
                            <span className="block text-xs text-slate-500">{moeda(item.valor_total)} total</span>
                          </td>
                        ) : null}
                        <td className="px-4 py-3">
                          {data(item.data_validade)}
                          <span className="block text-xs text-slate-500">
                            {item.status_validade}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          <span
                            className={`rounded-full px-2 py-1 text-xs font-bold ${
                              item.status_estoque === "ok"
                                ? "bg-emerald-500/10 text-emerald-300"
                                : "bg-red-500/10 text-red-300"
                            }`}
                          >
                            {item.status_estoque === "ok" ? "OK" : "Reposição"}
                          </span>
                        </td>
                        {canAdminister ? (
                          <td className="px-4 py-3 text-right">
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon"
                            aria-label={`Excluir ${item.nome}`}
                            disabled={busy}
                            onClick={() => {
                              if (!window.confirm(`Excluir o insumo “${item.nome}”?`)) return;
                              void operar(async () => {
                                await excluirInsumo(item.id);
                                setAviso(`Insumo “${item.nome}” excluído.`);
                              });
                            }}
                          >
                            <Trash2 className="size-4 text-red-300" />
                          </Button>
                          </td>
                        ) : null}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {canAdminister ? (
            <div className="space-y-6">
            <NovoInsumoForm
              busy={busy}
              onSubmit={(payload) =>
                operar(async () => {
                  const criado = await criarInsumo(payload);
                  setAviso(`Insumo “${criado.nome}” cadastrado no almoxarifado.`);
                })
              }
            />
            <LeituraForm
              busy={busy}
              onSubmit={(item) =>
                operar(async () => {
                  const resultado = await aplicarLeituraEstoque([item]);
                  setAviso(`${resultado.processados} item(ns) da leitura aplicado(s).`);
                })
              }
            />
            </div>
          ) : null}
        </section>
      </div>
    </main>
  );
}

function Metric({ label, value, attention = false }: { label: string; value: string; attention?: boolean }) {
  return (
    <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
      <p className="text-xs font-bold uppercase tracking-wide text-slate-500">{label}</p>
      <p className={`mt-2 text-2xl font-black tabular-nums ${attention ? "text-amber-300" : "text-white"}`}>
        {value}
      </p>
    </div>
  );
}

function NovoInsumoForm({
  busy,
  onSubmit,
}: {
  busy: boolean;
  onSubmit: (payload: Parameters<typeof criarInsumo>[0]) => Promise<void>;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    await onSubmit({
      nome: String(form.get("nome") || "").trim(),
      unidade_medida: String(form.get("unidade_medida") || "un"),
      saldo_atual: Number(form.get("saldo_atual") || 0),
      estoque_minimo: Number(form.get("estoque_minimo") || 0),
      custo_unitario: Number(form.get("custo_unitario") || 0),
      data_fabricacao: String(form.get("data_fabricacao") || "") || null,
      data_validade: String(form.get("data_validade") || "") || null,
      dias_alerta_vencimento: Number(form.get("dias_alerta_vencimento") || 15),
    });
    event.currentTarget.reset();
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
      <div className="mb-4 flex items-center gap-2">
        <PackagePlus className="size-5 text-blue-400" />
        <h2 className="font-bold">Cadastrar insumo</h2>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field name="nome" label="Nome" required className="sm:col-span-2" />
        <label className="text-xs font-semibold text-slate-400">
          Unidade
          <select name="unidade_medida" className="mt-1 h-10 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 text-sm text-white">
            {UNIDADES.map((unidade) => <option key={unidade}>{unidade}</option>)}
          </select>
        </label>
        <Field name="saldo_atual" label="Quantidade inicial" type="number" min="0" step="0.001" required />
        <Field name="estoque_minimo" label="Estoque mínimo" type="number" min="0" step="0.001" defaultValue="10" required />
        <Field name="custo_unitario" label="Custo unitário (R$)" type="number" min="0" step="0.01" required />
        <Field name="dias_alerta_vencimento" label="Alerta (dias)" type="number" min="1" defaultValue="15" required />
        <Field name="data_fabricacao" label="Fabricação" type="date" />
        <Field name="data_validade" label="Validade" type="date" />
      </div>
      <Button type="submit" className="mt-4 w-full" disabled={busy}>Salvar no almoxarifado</Button>
    </form>
  );
}

function LeituraForm({
  busy,
  onSubmit,
}: {
  busy: boolean;
  onSubmit: (item: Parameters<typeof aplicarLeituraEstoque>[0][number]) => Promise<void>;
}) {
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    await onSubmit({
      nome: String(form.get("nome") || "").trim(),
      quantidade: Number(form.get("quantidade") || 0),
      unidade: String(form.get("unidade") || "un"),
      data_validade: String(form.get("data_validade") || "") || null,
    });
    event.currentTarget.reset();
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
      <div className="mb-2 flex items-center gap-2">
        <CalendarClock className="size-5 text-violet-400" />
        <h2 className="font-bold">Aplicar leitura de entrada</h2>
      </div>
      <p className="mb-4 text-xs leading-5 text-slate-500">
        Registra a leitura já conferida: soma ao insumo existente ou cria um novo item, como no fluxo original.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field name="nome" label="Insumo" required className="sm:col-span-2" />
        <Field name="quantidade" label="Quantidade" type="number" min="0.001" step="0.001" required />
        <label className="text-xs font-semibold text-slate-400">
          Unidade
          <select name="unidade" className="mt-1 h-10 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 text-sm text-white">
            {UNIDADES.map((unidade) => <option key={unidade}>{unidade}</option>)}
          </select>
        </label>
        <Field name="data_validade" label="Validade" type="date" className="sm:col-span-2" />
      </div>
      <Button type="submit" variant="outline" className="mt-4 w-full" disabled={busy}>
        Aplicar leitura
      </Button>
    </form>
  );
}

function Field({ label, className = "", ...props }: React.InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <label className={`text-xs font-semibold text-slate-400 ${className}`}>
      {label}
      <input {...props} className="mt-1 h-10 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 text-sm text-white outline-none focus:border-blue-500" />
    </label>
  );
}
