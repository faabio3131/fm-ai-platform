"use client";

import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  type FiscalEnvironment,
  type FiscalProductCatalogResponse,
  type FiscalProductProfile,
  type FiscalProductProfileResponse,
  getFiscalProductCatalog,
  getFiscalProductProfile,
  registerFiscalProductProfile,
  reviseFiscalProductProfile,
} from "@/features/backoffice/fiscal/services/fiscal-api";

const PAGE_SIZE = 20;

const ORIGIN_OPTIONS = [
  "Nacional",
  "Estrangeira — importação direta",
  "Estrangeira — adquirida no mercado interno",
  "Nacional — conteúdo importado superior a 40% e até 70%",
  "Nacional — processo produtivo básico",
  "Nacional — conteúdo importado até 40%",
  "Estrangeira — importação direta sem similar nacional",
  "Estrangeira — mercado interno sem similar nacional",
  "Nacional — conteúdo importado superior a 70%",
] as const;

const FIELD_LABELS = [
  { key: "commercial_code", label: "Código comercial", required: true },
  { key: "description", label: "Descrição fiscal do produto", required: true },
  { key: "ncm", label: "NCM (8 dígitos)", required: true },
  { key: "cest", label: "CEST (quando aplicável)", required: false },
  { key: "commercial_unit", label: "Unidade comercial (ex.: UN, KG)", required: true },
  { key: "taxable_unit", label: "Unidade tributável", required: true },
  { key: "gtin", label: "GTIN ou SEM GTIN", required: true },
  { key: "fiscal_benefit_code", label: "Código do benefício fiscal (opcional)", required: false },
  { key: "ibs_cbs_classification_code", label: "Classificação IBS/CBS (opcional)", required: false },
] as const;

type FormKey = (typeof FIELD_LABELS)[number]["key"];

type FormFields = Record<FormKey, string>;

const EMPTY_FORM: FormFields = {
  commercial_code: "",
  description: "",
  ncm: "",
  cest: "",
  commercial_unit: "UN",
  taxable_unit: "UN",
  gtin: "SEM GTIN",
  fiscal_benefit_code: "",
  ibs_cbs_classification_code: "",
};

function formFromProfile(profile: FiscalProductProfile): FormFields {
  return {
    commercial_code: profile.commercial_code,
    description: profile.description,
    ncm: profile.ncm,
    cest: profile.cest ?? "",
    commercial_unit: profile.commercial_unit,
    taxable_unit: profile.taxable_unit,
    gtin: profile.gtin ?? "SEM GTIN",
    fiscal_benefit_code: profile.fiscal_benefit_code ?? "",
    ibs_cbs_classification_code: profile.ibs_cbs_classification_code ?? "",
  };
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export function FiscalProductProfileEditor({
  environment,
  onSaved,
}: {
  environment: FiscalEnvironment;
  onSaved: () => void;
}) {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [catalog, setCatalog] = useState<FiscalProductCatalogResponse | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(true);
  const [selected, setSelected] = useState<{ id: string; name: string } | null>(null);
  const [profileResponse, setProfileResponse] = useState<FiscalProductProfileResponse | null>(null);
  const [profileLoading, setProfileLoading] = useState(false);
  const [editing, setEditing] = useState(false);
  const [fields, setFields] = useState<FormFields>(EMPTY_FORM);
  const [origin, setOrigin] = useState(0);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const profileRequest = useRef(0);

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      if (!active) return;
      setCatalogLoading(true);
      void getFiscalProductCatalog(environment, {
        search, limit: PAGE_SIZE, offset,
      })
        .then((result) => {
          if (active) setCatalog(result);
        })
        .catch((error: unknown) => {
          if (active) {
            setCatalog(null);
            setMessage(errorMessage(error, "Erro ao carregar catálogo fiscal."));
          }
        })
        .finally(() => {
          if (active) setCatalogLoading(false);
        });
    }, 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [environment, search, offset, refresh]);

  async function openProduct(productId: string, productName: string): Promise<void> {
    setSelected({ id: productId, name: productName });
    setProfileResponse(null);
    const requestId = ++profileRequest.current;
    setProfileLoading(true);
    setEditing(false);
    setMessage(null);
    try {
      const result = await getFiscalProductProfile(environment, productId);
      if (requestId !== profileRequest.current) return;
      setProfileResponse(result);
      if (!result.configured) {
        setFields({
          ...EMPTY_FORM,
          commercial_code: productId,
          description: productName,
        });
        setOrigin(0);
      }
    } catch (error: unknown) {
      if (requestId === profileRequest.current) {
        setMessage(errorMessage(error, "Erro ao consultar classificação fiscal."));
      }
    } finally {
      if (requestId === profileRequest.current) setProfileLoading(false);
    }
  }

  function startRevision(profile: FiscalProductProfile): void {
    setFields(formFromProfile(profile));
    setOrigin(profile.origin);
    setEditing(true);
    setMessage(null);
  }

  function changeField(key: FormKey, value: string): void {
    setFields((current) => ({ ...current, [key]: value }));
  }

  async function save(): Promise<void> {
    if (!selected || !profileResponse) return;
    setSaving(true);
    setMessage(null);
    try {
      const payload = {
        environment,
        commercial_code: fields.commercial_code.trim(),
        description: fields.description.trim(),
        ncm: fields.ncm.trim(),
        cest: fields.cest.trim() || null,
        commercial_unit: fields.commercial_unit.trim().toUpperCase(),
        taxable_unit: fields.taxable_unit.trim().toUpperCase(),
        origin,
        gtin: fields.gtin.trim() || "SEM GTIN",
        fiscal_benefit_code: fields.fiscal_benefit_code.trim() || null,
        ibs_cbs_classification_code: fields.ibs_cbs_classification_code.trim() || null,
      };
      const result = profileResponse.profile
        ? await reviseFiscalProductProfile(selected.id, {
            ...payload,
            expected_version: profileResponse.profile.version,
          })
        : await registerFiscalProductProfile(selected.id, payload);
      setProfileResponse(result);
      setEditing(false);
      setRefresh((value) => value + 1);
      onSaved();
      setMessage(
        "Classificação fiscal salva e versionada nesta unidade e ambiente. " +
        "A emissão real ainda requer credenciais e homologação fiscal.",
      );
    } catch (error: unknown) {
      setMessage(errorMessage(error, "Não foi possível salvar a classificação."));
    } finally {
      setSaving(false);
    }
  }

  const chosenProfile = profileResponse?.profile;
  const showForm = profileResponse !== null && (!profileResponse.configured || editing);
  return (
    <section
      id="cadastro-fiscal-produtos"
      aria-label="Cadastro fiscal dos produtos"
      className="rounded-xl border border-slate-800 bg-slate-900 p-5"
    >
      <h2 className="font-semibold text-slate-100">Classificação fiscal dos produtos</h2>
      <p className="mt-1 text-sm text-slate-400">
        Selecione um produto do seu cardápio para configurar NCM, CEST, GTIN,
        origem, unidade e classificação tributária. Histórico preservado por unidade
        e ambiente. Confira os códigos com a contabilidade antes da emissão real.
      </p>

      <div className="mt-5 grid gap-5 lg:grid-cols-2">
        <div className="space-y-3">
          <label className="block space-y-1 text-sm text-slate-300">
            <span>Buscar produto por nome ou código</span>
            <Input
              aria-label="Buscar produto fiscal"
              value={search}
              placeholder="Pesquisar cardápio..."
              onChange={(event) => {
                setSearch(event.target.value);
                setOffset(0);
              }}
            />
          </label>
          {catalogLoading ? <p className="text-sm text-slate-400">Carregando produtos…</p> : null}
          {!catalogLoading && catalog && !catalog.available ? (
            <p role="status" className="text-sm text-amber-200">
              O catálogo desta unidade ainda não possui mapeamento operacional.
              Configure primeiro o cardápio na área Proprietário.
            </p>
          ) : null}
          {catalog && catalog.available ? (
            <>
              <div className="space-y-2" aria-label="Lista de produtos fiscais">
                {catalog.items.map((product) => (
                  <button
                    key={product.product_id}
                    type="button"
                    disabled={saving}
                    onClick={() => void openProduct(product.product_id, product.name)}
                    className={
                      "flex w-full items-center justify-between gap-2 rounded-lg border p-3 text-left text-sm transition " +
                      (selected?.id === product.product_id
                        ? "border-blue-400 bg-blue-950/30"
                        : "border-slate-700 bg-slate-950 hover:border-slate-500")
                    }
                  >
                    <span className="min-w-0 truncate text-slate-100">
                      {product.name} <span className="text-slate-500">#{product.product_id}</span>
                    </span>
                    <span className={product.classified ? "shrink-0 text-emerald-300" : "shrink-0 text-amber-300"}>
                      {product.classified ? `Fiscal v${product.version}` : "Pendente"}
                    </span>
                  </button>
                ))}
                {catalog.items.length === 0 ? (
                  <p className="py-3 text-sm text-slate-400">Nenhum produto encontrado.</p>
                ) : null}
              </div>
              <div className="flex items-center justify-between gap-3 text-xs text-slate-400">
                <span>
                  {catalog.total === 0 ? "0 produtos" : `${offset + 1}–${Math.min(offset + PAGE_SIZE, catalog.total)} de ${catalog.total}`}
                </span>
                <div className="flex gap-2">
                  <Button type="button" variant="outline" disabled={offset === 0 || catalogLoading} onClick={() => setOffset((n) => Math.max(0, n - PAGE_SIZE))}>Anterior</Button>
                  <Button type="button" variant="outline" disabled={offset + PAGE_SIZE >= catalog.total || catalogLoading} onClick={() => setOffset((n) => n + PAGE_SIZE)}>Próxima</Button>
                </div>
              </div>
            </>
          ) : null}
        </div>

        <div className="space-y-4 rounded-lg border border-slate-800 bg-slate-950 p-4">
          {!selected ? (
            <p className="text-sm text-slate-400">Selecione um produto da lista para cadastrar ou revisar sua ficha fiscal.</p>
          ) : (
            <>
              <h3 className="font-medium text-slate-100">{selected.name} · #{selected.id}</h3>
              {profileLoading ? <p className="text-sm text-slate-400">Consultando perfil fiscal…</p> : null}
              {!profileLoading && chosenProfile && !editing ? (
                <div className="space-y-3 text-sm">
                  <p className="font-medium text-emerald-300">Classificado · versão {chosenProfile.version}</p>
                  <dl className="grid grid-cols-2 gap-3">
                    <div><dt className="text-slate-400">NCM</dt><dd>{chosenProfile.ncm}</dd></div>
                    <div><dt className="text-slate-400">CEST</dt><dd>{chosenProfile.cest ?? "Não aplicável"}</dd></div>
                    <div><dt className="text-slate-400">Unidade</dt><dd>{chosenProfile.commercial_unit}</dd></div>
                    <div><dt className="text-slate-400">GTIN</dt><dd>{chosenProfile.gtin ?? "SEM GTIN"}</dd></div>
                    <div><dt className="text-slate-400">Origem</dt><dd>{chosenProfile.origin}</dd></div>
                    <div><dt className="text-slate-400">IBS/CBS</dt><dd>{chosenProfile.ibs_cbs_classification_code ?? "Não informado"}</dd></div>
                  </dl>
                  <p className="text-xs text-slate-400">
                    Revisões criam uma nova versão sem apagar a classificação de notas anteriores.
                  </p>
                  <Button type="button" variant="outline" onClick={() => startRevision(chosenProfile)}>
                    Revisar classificação
                  </Button>
                </div>
              ) : null}
              {showForm && !profileLoading ? (
                <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); void save(); }}>
                  <p className="text-sm text-amber-200">
                    {editing ? "Revisão versionada: confira os códigos fiscais antes de substituir o perfil ativo." : "Cadastro inicial: confirme as informações fiscais com a contabilidade."}
                  </p>
                  <div className="grid gap-3 sm:grid-cols-2">
                    {FIELD_LABELS.map(({ key, label, required }) => (
                      <label key={key} className="space-y-1 text-xs text-slate-300">
                        <span>{label}</span>
                        <Input
                          aria-label={label}
                          value={fields[key]}
                          onChange={(event) => changeField(key, event.target.value)}
                          required={required}
                          disabled={saving}
                        />
                      </label>
                    ))}
                    <label className="space-y-1 text-xs text-slate-300">
                      <span>Origem da mercadoria (0–8)</span>
                      <select
                        aria-label="Origem fiscal do produto"
                        value={origin}
                        disabled={saving}
                        onChange={(event) => setOrigin(Number(event.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
                      >
                        {ORIGIN_OPTIONS.map((label, n) => (
                          <option key={n} value={n}>{n} — {label}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <div className="flex gap-2">
                    <Button type="submit" disabled={saving}>
                      {saving ? "Salvando…" : editing ? "Salvar nova versão" : "Cadastrar classificação"}
                    </Button>
                    {editing ? (
                      <Button type="button" variant="outline" disabled={saving} onClick={() => setEditing(false)}>
                        Cancelar revisão
                      </Button>
                    ) : null}
                  </div>
                </form>
              ) : null}
            </>
          )}
        </div>
      </div>
      {message ? <p className="mt-3 text-sm text-sky-200" role="status">{message}</p> : null}
    </section>
  );
}
