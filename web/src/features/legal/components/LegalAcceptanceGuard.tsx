"use client";

import Link from "next/link";
import { FileCheck2, Loader2, LogOut } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { endAuthSession, useAuthStore } from "@/features/auth/store/auth-store";
import {
  acceptLegalDocuments,
  getLegalAcceptanceStatus,
  type LegalAcceptanceStatus,
  type LegalDocumentType,
} from "@/features/legal/services/legal-api";

const EXEMPT_PATHS = ["/login", "/signup", "/cardapio", "/legal"] as const;

const LABELS: Record<LegalDocumentType, string> = {
  terms: "Termos de Uso",
  privacy: "Política de Privacidade e LGPD",
  dpa: "Anexo de Tratamento de Dados (DPA)",
  refund: "Política de Reembolso e Cancelamento",
  cookies: "Aviso de Cookies",
};

function isProtectedPath(pathname: string): boolean {
  return !EXEMPT_PATHS.some(
    (path) => pathname === path || pathname.startsWith(`${path}/`),
  );
}

/**
 * Aceite jurídico no primeiro acesso.
 *
 * Quem compra pelo checkout da Cakto chega sem ter passado pelo cadastro e,
 * por isso, aceita aqui os documentos vigentes. O servidor grava versão, hash,
 * data, IP e navegador. A tela só aparece quando o servidor diz que a
 * exigência está ligada (enforced); a API bloqueia a operação de qualquer
 * forma quando ligada, então uma falha de leitura aqui não libera nada.
 */
export function LegalAcceptanceGuard({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const auth = useAuthStore();
  const protectedPath = isProtectedPath(pathname);
  const [status, setStatus] = useState<LegalAcceptanceStatus | null>(null);
  const [checked, setChecked] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!protectedPath || auth.status !== "authenticated") {
      return;
    }
    try {
      setStatus(await getLegalAcceptanceStatus());
    } catch {
      setStatus(null);
    }
  }, [auth.status, protectedPath]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load, auth.tenantId]);

  const accept = useCallback(async () => {
    if (!status) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      setStatus(await acceptLegalDocuments(status.pending));
    } catch {
      setError(
        "Não foi possível registrar o aceite. A versão dos documentos pode ter mudado: recarregue a página e tente de novo.",
      );
    } finally {
      setSaving(false);
    }
  }, [status]);

  if (
    !protectedPath ||
    auth.status !== "authenticated" ||
    status === null ||
    !status.enforced ||
    !status.blocked
  ) {
    return children;
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-950 px-5 py-10 text-white">
      <section className="w-full max-w-xl rounded-3xl border border-slate-800 bg-slate-900/90 p-6 shadow-2xl md:p-8">
        <FileCheck2 className="mb-4 size-8 text-blue-300" />
        <h1 className="text-xl font-semibold">Antes de continuar, leia e aceite os documentos</h1>
        <p className="mt-2 text-sm leading-6 text-slate-400">
          Eles explicam como o Kordena funciona, como tratamos os dados da sua empresa e dos seus
          clientes e como funcionam cancelamento e reembolso.
        </p>
        <ul className="mt-5 space-y-2">
          {status.pending.map((document) => (
            <li key={document.document_type}>
              <Link
                href={document.public_path}
                target="_blank"
                className="text-sm font-semibold text-blue-300 hover:text-blue-200"
              >
                {LABELS[document.document_type] ?? document.document_type} v{document.version}
              </Link>
            </li>
          ))}
        </ul>
        <label className="mt-5 flex items-start gap-2.5 text-sm leading-6 text-slate-300">
          <input
            name="legal_acceptance"
            type="checkbox"
            className="mt-1.5"
            checked={checked}
            onChange={(event) => setChecked(event.target.checked)}
          />
          <span>
            Li e aceito os Termos de Uso, a Política de Reembolso e Cancelamento e o DPA, e declaro
            ter lido a Política de Privacidade e o Aviso de Cookies.
          </span>
        </label>
        {error ? (
          <p role="alert" className="mt-4 rounded-xl border border-rose-400/20 bg-rose-400/10 p-3 text-sm text-rose-100">
            {error}
          </p>
        ) : null}
        <div className="mt-6 flex gap-3">
          <Button className="flex-1" disabled={!checked || saving} onClick={() => void accept()}>
            {saving ? <Loader2 className="size-4 animate-spin" /> : <FileCheck2 className="size-4" />}
            {saving ? "Registrando…" : "Aceitar e continuar"}
          </Button>
          <Button
            variant="outline"
            onClick={() => void endAuthSession().finally(() => router.replace("/login"))}
          >
            <LogOut className="size-4" />
            Sair
          </Button>
        </div>
      </section>
    </main>
  );
}
