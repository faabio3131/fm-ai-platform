import type { Metadata } from "next";

import { AuthSessionGuard } from "@/features/auth/components/AuthSessionGuard";
import { CommercialAccessGuard } from "@/features/commercial/components/CommercialAccessGuard";
import { CookieNotice } from "@/features/legal/components/CookieNotice";
import { LegalAcceptanceGuard } from "@/features/legal/components/LegalAcceptanceGuard";
import { UnifiedAppShell } from "@/features/shell/components/UnifiedAppShell";
import { THEME_BOOT_SCRIPT } from "@/components/theme/theme-boot";

import "./globals.css";

export const metadata: Metadata = {
  title: "Kordena Enterprise",
  description: "Kordena — O cérebro da sua operação.",
  icons: {
    icon: "/kordena-brain-mark-v2.png",
    apple: "/kordena-brain-mark-v2.png",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="pt-BR" className="dark" data-theme="dark" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body>
        <AuthSessionGuard>
          <LegalAcceptanceGuard>
            <CommercialAccessGuard>
              <UnifiedAppShell>{children}</UnifiedAppShell>
            </CommercialAccessGuard>
          </LegalAcceptanceGuard>
        </AuthSessionGuard>
        <CookieNotice />
      </body>
    </html>
  );
}
