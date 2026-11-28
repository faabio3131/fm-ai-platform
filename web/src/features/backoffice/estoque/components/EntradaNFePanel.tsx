"use client";

import { FileCode2, LoaderCircle } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  lancarEntradaNFe,
  previaEntradaNFe,
  type EstoqueInsumo,
  type NFeImpactoFicha,
  type NFeLancamento,
  type NFePrevia,
} from "@/features/backoffice/estoque/services/estoque-api";

const NFE_ERRORS: Record<string, string> = {
  "estoque.nfe_cnpj_unidade_nao_configurado":
    "Cadastre o CNPJ da unidade em Fiscal (emitente) para conferir se a nota foi emitida para esta loja.",
  "estoque.nfe_de_outro_destinatario": "Esta NF-e foi emitida para outro CNPJ. Ela não entra no estoque desta unidade.",
  "estoque.nfe_invalida": "O arquivo não é um XML de NF-e modelo 55 válido.",
  "estoque.nfe_ja_lancada": "Esta NF-e já foi lançada no estoque desta unidade.",
  "estoque.nfe_tipo_invalido": "Envie o arquivo .xml da nota.",
  "estoque.nfe_insumo_fora_do_escopo": "Um dos insumos escolhidos não pertence a esta unidade.",
  "estoque.nfe_quantidade_invalida": "Confira as quantidades: precisam ser maiores que zero.",
  "seguranca.admin_step_up_exigido": "Confirme sua identidade na área do proprietário para lançar a nota.",
};

function brl(value: number): string {
  return value.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

function pct(part: number, whole: number): string {
  if (!whole) return "—";
  return `${((part / whole) * 100).toLocaleString("pt-BR", { maximumFractionDigits: 1 })}%`;
}

function errorText(error: unknown): string {
  const code = (error as { code?: string } | null)?.code;
  if (code && NFE_ERRORS[code]) return NFE_ERRORS[code];
  return error instanceof Error ? error.message : "Não foi possível processar a NF-e.";
}

interface LineDraft {
  insumoId: string;
  quantidade: string;
}

function ImpactTable({ rows }: { rows: NFeImpactoFicha[] }) {
  if (!rows.length) return null;
  return (
    <div className="rounded-xl border border-amber-400/30 bg-amber-400/[0.06] p-3">
      <p className="text-sm font-bold text-amber-200">Impacto nas fichas técnicas</p>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-slate-400">
              <th className="py-1 pr-3 font-medium">Produto</th>
              <th className="py-1 pr-3 text-right font-medium">Preço</th>
              <th className="py-1 pr-3 text-right font-medium">Custo atual</th>
              <th className="py-1 text-right font-medium">Custo com a nota</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.produto_id} className="border-t border-white/10">
                <td className="py-1.5 pr-3 text-slate-100">{row.produto_nome}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums">{brl(row.preco)}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums">
                  {brl(row.cmv_atual)} <span className="text-slate-400">({pct(row.cmv_atual, row.preco)})</span>
                </td>
                <td className={`py-1.5 text-right font-bold tabular-nums ${row.cmv_novo > row.cmv_atual ? "text-red-300" : "text-emerald-300"}`}>
                  {brl(row.cmv_novo)} <span className="font-normal">({pct(row.cmv_novo, row.preco)})</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** Entrada de estoque pelo XML da NF-e de compra: prévia, conferência e lançamento. */
export function EntradaNFePanel({
  insumos,
  busy,
  onBusy,
  onDone,
}: {
  insumos: EstoqueInsumo[];
  busy: boolean;
  onBusy: (busy: boolean) => void;
  onDone: (message: string) => Promise<void>;
}) {
  const [xml, setXml] = useState<string | null>(null);
  const [fileName, setFileName] = useState("");
  const [preview, setPreview] = useState<NFePrevia | null>(null);
  const [lines, setLines] = useState<Record<number, LineDraft>>({});
  const [result, setResult] = useState<NFeLancamento | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function readPreview(content: string) {
    onBusy(true);
    setError(null);
    setResult(null);
    try {
      const next = await previaEntradaNFe(content);
      setPreview(next);
      setLines(
        Object.fromEntries(
          next.itens.map((item) => [
            item.linha,
            { insumoId: item.insumo_sugerido?.id ?? "", quantidade: String(item.quantidade) },
          ]),
        ),
      );
    } catch (caught) {
      setPreview(null);
      setError(errorText(caught));
    } finally {
      onBusy(false);
    }
  }

  async function confirm() {
    if (!xml || !preview) return;
    const confirmed = preview.itens
      .filter((item) => lines[item.linha]?.insumoId)
      .map((item) => ({
        linha: item.linha,
        insumo_id: Number(lines[item.linha].insumoId),
        quantidade: Number(lines[item.linha].quantidade.replace(",", ".")),
      }));
    if (!confirmed.length) {
      setError("Escolha o insumo de pelo menos um item da nota.");
      return;
    }
    if (confirmed.some((line) => !Number.isFinite(line.quantidade) || line.quantidade <= 0)) {
      setError(NFE_ERRORS["estoque.nfe_quantidade_invalida"]);
      return;
    }
    onBusy(true);
    setError(null);
    try {
      const done = await lancarEntradaNFe(xml, confirmed);
      setResult(done);
      setPreview(null);
      setXml(null);
      setFileName("");
      await onDone(`NF-e de ${done.fornecedor_nome} lançada: ${done.insumos.length} insumo(s) com saldo e custo atualizados.`);
    } catch (caught) {
      setError(errorText(caught));
    } finally {
      onBusy(false);
    }
  }

  const ignored = preview ? preview.itens.filter((item) => !lines[item.linha]?.insumoId).length : 0;

  return (
    <section className="rounded-2xl border border-blue-400/20 bg-blue-500/5 p-5" aria-label="Entrada por NF-e">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <label className="block flex-1 text-xs font-semibold text-slate-400">
          <span className="flex items-center gap-2 text-base font-bold text-white">
            <FileCode2 className="size-5 text-blue-300" /> Entrada por NF-e (XML)
          </span>
          <span className="mt-1 block text-sm font-normal text-slate-400">
            Envie o XML da nota de compra. O Kordena confere se a nota é desta unidade, sugere o insumo de cada item e mostra o impacto no custo das fichas antes de gravar.
          </span>
          <input
            type="file"
            accept=".xml,application/xml,text/xml"
            aria-label="Arquivo XML da NF-e"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              setPreview(null);
              setResult(null);
              setError(null);
              if (!file) return;
              setFileName(file.name);
              void file.text().then((content) => {
                setXml(content);
                void readPreview(content);
              });
            }}
            className="mt-3 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-300 file:mr-3 file:rounded-md file:border-0 file:bg-blue-500/20 file:px-3 file:py-1 file:text-blue-200"
          />
        </label>
        {busy && fileName ? <LoaderCircle className="size-5 animate-spin text-blue-300" aria-label="Processando" /> : null}
      </div>

      {error ? (
        <p role="alert" className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-200">{error}</p>
      ) : null}

      {preview ? (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            <b className="text-white">{preview.fornecedor_nome}</b>
            <span className="text-slate-400">CNPJ {preview.fornecedor_cnpj}</span>
            <span className="text-slate-400">emitida em {new Date(preview.emitida_em).toLocaleDateString("pt-BR")}</span>
            <span className="font-mono text-xs text-slate-500">{preview.chave_acesso}</span>
          </div>
          {preview.ja_lancada ? (
            <p className="rounded-xl border border-amber-400/40 bg-amber-400/10 px-4 py-3 text-sm font-semibold text-amber-200">{NFE_ERRORS["estoque.nfe_ja_lancada"]}</p>
          ) : null}
          <div className="space-y-2">
            {preview.itens.map((item) => {
              const draft = lines[item.linha] ?? { insumoId: "", quantidade: String(item.quantidade) };
              const chosen = insumos.find((insumo) => insumo.id === draft.insumoId);
              const quantity = Number(draft.quantidade.replace(",", "."));
              const newCost = quantity > 0 ? item.valor_total / quantity : 0;
              return (
                <div key={item.linha} className="grid gap-2 rounded-xl border border-white/10 bg-slate-950/60 p-3 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_9rem_minmax(0,1fr)] lg:items-end">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-bold text-white" title={item.descricao}>{item.descricao}</p>
                    <p className="text-xs text-slate-400">
                      {item.quantidade.toLocaleString("pt-BR")} {item.unidade} × {brl(item.valor_unitario)} = {brl(item.valor_total)}
                    </p>
                  </div>
                  <label className="text-xs text-slate-300">
                    Insumo
                    <select
                      value={draft.insumoId}
                      onChange={(event) => setLines((current) => ({ ...current, [item.linha]: { ...draft, insumoId: event.target.value } }))}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white"
                    >
                      <option value="">Não lançar este item</option>
                      {insumos.map((insumo) => (
                        <option key={insumo.id} value={insumo.id}>{insumo.nome} ({insumo.unidade_medida})</option>
                      ))}
                    </select>
                  </label>
                  <label className="text-xs text-slate-300">
                    Quantidade{chosen ? ` em ${chosen.unidade_medida}` : ""}
                    <input
                      inputMode="decimal"
                      value={draft.quantidade}
                      onChange={(event) => setLines((current) => ({ ...current, [item.linha]: { ...draft, quantidade: event.target.value } }))}
                      className="mt-1 w-full rounded-lg border border-slate-600 bg-slate-950 p-2 text-sm text-white"
                    />
                  </label>
                  <p className="text-xs text-slate-400">
                    {chosen ? (
                      <>Custo unitário {brl(chosen.custo_unitario)} → <b className={newCost > chosen.custo_unitario ? "text-red-300" : "text-emerald-300"}>{brl(newCost)}</b></>
                    ) : (
                      "Escolha o insumo para ver o custo."
                    )}
                  </p>
                </div>
              );
            })}
          </div>
          <p className="text-xs text-slate-400">
            Quando a unidade da nota for diferente da do insumo (ex.: 2 caixas = 24 unidades), ajuste a quantidade: o custo unitário passa a ser o valor do item dividido por ela.
          </p>
          <ImpactTable rows={preview.impacto_fichas} />
          <Button type="button" disabled={busy || preview.ja_lancada} onClick={() => void confirm()}>
            {busy ? <LoaderCircle className="animate-spin" /> : <FileCode2 />}
            Lançar no estoque{ignored ? ` (${ignored} item(ns) ignorado(s))` : ""}
          </Button>
        </div>
      ) : null}

      {result ? (
        <div className="mt-4 space-y-3">
          <ul className="space-y-1 text-sm text-slate-200">
            {result.insumos.map((insumo) => (
              <li key={insumo.insumo_id}>
                <b>{insumo.nome}</b>: +{insumo.quantidade_entrada.toLocaleString("pt-BR")} (saldo {insumo.saldo_novo.toLocaleString("pt-BR")}) · custo {brl(insumo.custo_anterior)} → {brl(insumo.custo_novo)}
              </li>
            ))}
          </ul>
          <ImpactTable rows={result.impacto_fichas} />
        </div>
      ) : null}
    </section>
  );
}
