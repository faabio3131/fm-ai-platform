"use client";

import { Moon, Sun } from "lucide-react";
import { useSyncExternalStore } from "react";

export type KordenaTheme = "dark" | "light";

import { THEME_STORAGE_KEY } from "@/components/theme/theme-boot";

function readTheme(): KordenaTheme {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function applyTheme(theme: KordenaTheme): void {
  document.documentElement.dataset.theme = theme;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    // Armazenamento indisponível: o tema vale só para esta aba.
  }
  window.dispatchEvent(new Event(THEME_EVENT));
}

const THEME_EVENT = "kordena:theme";

function subscribe(callback: () => void): () => void {
  window.addEventListener(THEME_EVENT, callback);
  return () => window.removeEventListener(THEME_EVENT, callback);
}

/** Alterna entre o tema escuro padrão e o tema claro de balcão e cozinha. */
export function ThemeToggle({ compact = false, className = "" }: { compact?: boolean; className?: string }) {
  const theme = useSyncExternalStore<KordenaTheme>(subscribe, readTheme, () => "dark");

  const next: KordenaTheme = theme === "dark" ? "light" : "dark";
  const label = next === "light" ? "Tema claro — balcão e cozinha" : "Tema escuro";

  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={theme === "light"}
      onClick={() => {
        applyTheme(next);
      }}
      className={[
        "flex items-center justify-center gap-2 rounded-xl border border-[var(--shell-border)] bg-[var(--card)] text-sm font-semibold text-slate-200 transition-colors hover:border-blue-500/40",
        compact ? "size-9" : "min-h-10 w-full px-3",
        className,
      ].join(" ")}
    >
      {next === "light" ? <Sun className="size-4" /> : <Moon className="size-4" />}
      {compact ? null : <span className="truncate">{label}</span>}
    </button>
  );
}
