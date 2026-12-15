"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

const STORAGE_KEY = "kordena-cookie-notice";

/**
 * Aviso de cookies. O Kordena usa só cookies necessários (sessão) e
 * preferências locais (tema), sem rastreamento ou publicidade, então o aviso
 * informa e não pede consentimento. Fechar o aviso grava só a data em que foi
 * visto, neste navegador.
 */
export function CookieNotice() {
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      try {
        setVisible(window.localStorage.getItem(STORAGE_KEY) === null);
      } catch {
        setVisible(true);
      }
    }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  if (!visible) {
    return null;
  }

  function dismiss() {
    try {
      window.localStorage.setItem(STORAGE_KEY, new Date().toISOString());
    } catch {
      // Sem armazenamento local, o aviso volta na próxima visita.
    }
    setVisible(false);
  }

  return (
    <div
      role="region"
      aria-label="Aviso de cookies"
      className="fixed inset-x-3 bottom-3 z-50 mx-auto flex max-w-3xl flex-wrap items-center gap-3 rounded-2xl border border-slate-700 bg-slate-900/95 p-4 text-sm text-slate-300 shadow-2xl"
    >
      <p className="min-w-0 flex-1 leading-6">
        Usamos apenas cookies necessários para manter você conectado e lembrar suas preferências.
        Não usamos cookies de publicidade ou rastreamento.{" "}
        <Link href="/legal/cookies" className="font-semibold text-blue-300 hover:text-blue-200">
          Saiba mais
        </Link>
      </p>
      <button
        type="button"
        onClick={dismiss}
        className="rounded-lg border border-slate-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
      >
        Entendi
      </button>
    </div>
  );
}
