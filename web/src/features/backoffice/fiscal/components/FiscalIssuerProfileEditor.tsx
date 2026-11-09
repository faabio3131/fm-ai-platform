"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  type FiscalEnvironment,
  type FiscalIssuerResponse,
  getFiscalIssuerProfile,
  registerFiscalIssuerProfile,
  reviseFiscalIssuerProfile,
} from "@/features/backoffice/fiscal/services/fiscal-api";

const INITIAL = {
  cnpj: "",
  legal_name: "",
  trade_name: "",
  primary_cnae: "",
  state_registration_number: "",
  municipal_registration: "",
  street: "",
  number: "",
  district: "",
  municipality_name: "",
  municipality_ibge_code: "",
  state_code: "",
  postal_code: "",
  complement: "",
};

type FieldKey = keyof typeof INITIAL;

const FIELDS: Array<{ key: FieldKey; label: string; placeholder?: string }> = [
  { key: "cnpj", label: "CNPJ do estabelecimento", placeholder: "00.000.000/0000-00" },
  { key: "legal_name", label: "Razão social" },
  { key: "trade_name", label: "Nome fantasia (opcional)" },
  { key: "primary_cnae", label: "CNAE principal (7 dígitos)" },
  { key: "state_registration_number", label: "Inscrição estadual (quando não isento)" },
  { key: "municipal_registration", label: "Inscrição municipal (opcional)" },
  { key: "street", label: "Logradouro" },
  { key: "number", label: "Número" },
  { key: "complement", label: "Complemento (opcional)" },
  { key: "district", label: "Bairro" },
  { key: "municipality_name", label: "Município" },
  { key: "municipality_ibge_code", label: "Código IBGE do município (7 dígitos)" },
  { key: "state_code", label: "UF (sigla)" },
  { key: "postal_code", label: "CEP (8 dígitos)" },
];

export function FiscalIssuerProfileEditor({
  environment,
}: {
  environment: FiscalEnvironment;
}) {
  const [issuer, setIssuer] = useState<FiscalIssuerResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [editing, setEditing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [fields, setFields] = useState(INITIAL);
  const [taxRegime, setTaxRegime] = useState(1);
  const [exempt, setExempt] = useState(false);

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      void getFiscalIssuerProfile(environment)
        .then((data) => {
          if (active) setIssuer(data);
        })
        .catch((error: unknown) => {
          if (active) setMessage(error instanceof Error ? error.message : "Falha ao consultar emitente.");
        })
        .finally(() => {
          if (active) setLoading(false);
        });
    }, 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [environment]);

  function startRevision(): void {
    const current = issuer?.profile;
    if (!current) return;
    setFields({
      cnpj: current.cnpj,
      legal_name: current.legal_name,
      trade_name: current.trade_name ?? "",
      primary_cnae: current.primary_cnae,
      state_registration_number: current.state_registration_number ?? "",
      municipal_registration: current.municipal_registration ?? "",
      street: current.address.street,
      number: current.address.number,
      district: current.address.district,
      municipality_name: current.address.municipality_name,
      municipality_ibge_code: current.address.municipality_ibge_code,
      state_code: current.address.state_code,
      postal_code: current.address.postal_code,
      complement: current.address.complement ?? "",
    });
    setExempt(current.state_registration_exempt);
    setTaxRegime(current.tax_regime);
    setMessage(null);
    setEditing(true);
  }

  function updateField(key: FieldKey, value: string): void {
    setFields((current) => ({ ...current, [key]: value }));
  }

  async function save(): Promise<void> {
    setSaving(true);
    setMessage(null);
    try {
      const payload = {
        environment,
        cnpj: fields.cnpj.trim(),
        legal_name: fields.legal_name.trim(),
        trade_name: fields.trade_name.trim() || null,
        primary_cnae: fields.primary_cnae.trim(),
        tax_regime: taxRegime,
        state_registration_number: exempt ? null : fields.state_registration_number.trim(),
        state_registration_exempt: exempt,
        municipal_registration: fields.municipal_registration.trim() || null,
        address: {
          street: fields.street.trim(),
          number: fields.number.trim(),
          complement: fields.complement.trim() || null,
          district: fields.district.trim(),
          municipality_name: fields.municipality_name.trim(),
          municipality_ibge_code: fields.municipality_ibge_code.trim(),
          state_code: fields.state_code.trim().toUpperCase(),
          postal_code: fields.postal_code.trim(),
        },
      };
      const result = issuer?.profile
        ? await reviseFiscalIssuerProfile({ ...payload, expected_version: issuer.profile.version })
        : await registerFiscalIssuerProfile(payload);
      setIssuer(result);
      setEditing(false);
      setMessage("Versão fiscal salva nesta unidade. A emissão real exige homologação e credenciais oficiais.");
    } catch (error: unknown) {
      setMessage(error instanceof Error ? error.message : "Não foi possível salvar o emitente.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="Cadastro do emitente fiscal" className="rounded-xl border border-slate-800 bg-slate-900 p-5">
      <div className="mb-4">
        <h2 className="font-semibold text-slate-100">Cadastro fiscal do estabelecimento</h2>
        <p className="mt-1 text-sm text-slate-400">
          Dados do emitente por unidade e ambiente. A FM fornece o motor fiscal; o estabelecimento
          preenche seus dados, certificado e credenciais quando estiver pronto para a homologação.
          Este cadastro não autoriza transmissão fiscal.
        </p>
      </div>

      {loading ? <p className="text-sm text-slate-400">Consultando emitente fiscal…</p> : null}

      {!loading && issuer?.configured && issuer.profile ? (
        <div className="space-y-3 rounded-lg border border-emerald-700/40 bg-emerald-950/20 p-4 text-sm">
          <p className="font-semibold text-emerald-200">Emitente cadastrado neste ambiente</p>
          <dl className="grid gap-2 sm:grid-cols-2">
            <div><dt className="text-slate-400">Razão social</dt><dd>{issuer.profile.legal_name}</dd></div>
            <div><dt className="text-slate-400">CNPJ</dt><dd>{issuer.profile.cnpj}</dd></div>
            <div><dt className="text-slate-400">CNAE</dt><dd>{issuer.profile.primary_cnae}</dd></div>
            <div><dt className="text-slate-400">UF / Município</dt><dd>{issuer.profile.address.state_code} · {issuer.profile.address.municipality_name}</dd></div>
            <div><dt className="text-slate-400">Versão fiscal</dt><dd>{issuer.profile.version}</dd></div>
            <div><dt className="text-slate-400">Ambiente</dt><dd>{issuer.environment === "production" ? "Produção" : "Homologação"}</dd></div>
          </dl>
          <p className="text-xs text-slate-400">
            O histórico das versões anteriores é preservado. Uma revisão fiscal não herda homologação
            nem dispensa a conferência pela contabilidade.
          </p>
          {!editing ? <Button type="button" variant="outline" onClick={startRevision}>Revisar dados fiscais</Button> : null}
        </div>
      ) : null}

      {!loading && issuer && (!issuer.configured || editing) ? (
        <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void save(); }}>
          <p className="text-sm text-amber-200">
            {editing ? "Revisão de versão fiscal: os dados anteriores continuarão no histórico." : "Emitente ainda não cadastrado neste ambiente."}
            {" "}Confira os dados com a contabilidade antes de salvar.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {FIELDS.map(({ key, label, placeholder }) => (
              <label key={key} className="space-y-1 text-xs text-slate-300">
                <span>{label}</span>
                <Input
                  aria-label={label}
                  placeholder={placeholder ?? label}
                  value={fields[key]}
                  onChange={(event) => updateField(key, event.target.value)}
                  disabled={saving || (key === "state_registration_number" && exempt)}
                  required={!["trade_name", "municipal_registration", "complement"].includes(key) && !(key === "state_registration_number" && exempt)}
                />
              </label>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-5">
            <label className="space-x-2 text-sm text-slate-300">
              <span>Regime tributário (CRT)</span>
              <select
                aria-label="Regime tributário"
                value={taxRegime}
                disabled={saving}
                onChange={(event) => setTaxRegime(Number(event.target.value))}
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2"
              >
                <option value={1}>1 — Simples Nacional</option>
                <option value={2}>2 — Simples (excesso sublimite)</option>
                <option value={3}>3 — Regime normal</option>
                <option value={4}>4 — MEI</option>
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm text-slate-300">
              <input type="checkbox" checked={exempt} onChange={(event) => setExempt(event.target.checked)} disabled={saving} />
              Isento de inscrição estadual
            </label>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={saving}>{saving ? "Salvando…" : editing ? "Salvar nova versão fiscal" : "Cadastrar emitente fiscal"}</Button>
            {editing ? <Button type="button" variant="outline" disabled={saving} onClick={() => setEditing(false)}>Cancelar revisão</Button> : null}
          </div>
        </form>
      ) : null}

      {message ? <p role="status" className="mt-4 text-sm text-sky-200">{message}</p> : null}
    </section>
  );
}
