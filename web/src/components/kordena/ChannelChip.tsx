/** Rótulo e cor por canal de venda — padrão do protótipo aprovado em 28/11/2026. */

const CHANNELS: Record<string, { label: string; color: string }> = {
  salao: { label: "Salão", color: "var(--channel-salao)" },
  mesa: { label: "Salão", color: "var(--channel-salao)" },
  garcom: { label: "Salão", color: "var(--channel-salao)" },
  qr_mesa: { label: "Mesa (QR)", color: "var(--channel-salao)" },
  presencial: { label: "Balcão", color: "var(--channel-balcao)" },
  balcao: { label: "Balcão", color: "var(--channel-balcao)" },
  pdv: { label: "Balcão", color: "var(--channel-balcao)" },
  retirada: { label: "Retirada", color: "var(--channel-balcao)" },
  delivery_proprio: { label: "Delivery próprio", color: "var(--channel-delivery-proprio)" },
  telefone: { label: "Telefone", color: "var(--channel-delivery-proprio)" },
  whatsapp: { label: "WhatsApp", color: "var(--channel-whatsapp)" },
  mica: { label: "Atendente IA", color: "var(--channel-whatsapp)" },
  ifood: { label: "iFood", color: "var(--channel-ifood)" },
  food99: { label: "99Food", color: "var(--channel-99food)" },
  keeta: { label: "Keeta", color: "#ca8a04" },
  marketplace: { label: "Marketplace", color: "#64748b" },
};

export function channelInfo(channel: string): { label: string; color: string } {
  return (
    CHANNELS[channel] ?? {
      label: channel.replace(/_/g, " ").replace(/\b\w/g, (char) => char.toUpperCase()),
      color: "#64748b",
    }
  );
}

export function ChannelChip({ channel, className = "" }: { channel: string; className?: string }) {
  const info = channelInfo(channel);
  return (
    <span
      className={`inline-flex shrink-0 items-center whitespace-nowrap rounded-md px-1.5 py-0.5 text-[11px] font-bold leading-4 ${className}`}
      style={{ background: info.color, color: "#ffffff" }}
    >
      {info.label}
    </span>
  );
}
