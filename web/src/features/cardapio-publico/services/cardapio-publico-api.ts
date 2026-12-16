import { API_BASE_URL } from "@/lib/api";

export interface ItemCardapioPublico {
  produto_id: string;
  nome: string;
  preco: string;
  estoque_disponivel: string;
  versao: number;
}

export interface OpcoesPagamentoCardapio {
  pix_agora_disponivel: boolean;
  cartao_agora_disponivel: boolean;
  pagador_exigido_pix: boolean;
  pagador_exigido_cartao: boolean;
  na_entrega: string[];
}

export interface CardapioPublico {
  public_id: string;
  slug: string;
  empresa: string;
  unidade: string;
  tipo_unidade: string;
  itens: ItemCardapioPublico[];
  pagamento?: OpcoesPagamentoCardapio;
}

export interface CobrancaPublica {
  provedor: string;
  status_provedor: string;
  pix_copia_cola: string | null;
  qr_code_url: string | null;
  qr_code_base64: string | null;
  pagamento_url: string | null;
  expira_em: string | null;
}

export interface PagadorCheckout {
  nome: string;
  email: string;
  documento: string;
}

export interface PublicacaoCardapio {
  unidade_id: string;
  public_id: string | null;
  slug: string | null;
  publicada: boolean;
  url_publica: string | null;
  versao: number;
}

export interface ResultadoCheckoutPublico {
  pedido_id: string;
  status: string;
  total: string;
  pagamento_id: string | null;
  pagamento_status: string | null;
  metodo_pagamento?: string | null;
  momento_pagamento?: string | null;
  cobranca?: CobrancaPublica | null;
  cobranca_erro?: string | null;
}

export interface StatusPedidoPublico {
  pedido_id: string;
  status: string;
  total: string;
  pagamento_id: string | null;
  pagamento_status: string | null;
  metodo_pagamento: string | null;
  momento_pagamento: string | null;
  forma_rotulo: string | null;
  troco_para: string | null;
  status_cobranca: string | null;
}

async function lerErro(response: Response, fallback: string): Promise<never> {
  let mensagem = fallback;
  try {
    const data = await response.json() as { erro?: string };
    if (data.erro) mensagem = data.erro;
  } catch {
    // resposta sem JSON: mantém mensagem segura de fallback
  }
  throw new Error(mensagem);
}

export async function carregarCardapioPublico(publicId: string): Promise<CardapioPublico> {
  const response = await fetch(`${API_BASE_URL}/v1/publico/cardapio/${encodeURIComponent(publicId)}`, {
    method: "GET",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) return lerErro(response, "Cardápio indisponível no momento.");
  return await response.json() as CardapioPublico;
}

export async function finalizarCheckoutPublico(
  publicId: string,
  payload: {
    itens: { produto_id: string; quantidade: number }[];
    metodo_pagamento: string;
    idempotency_key: string;
    momento_pagamento?: string;
    troco_para?: string;
    pagador?: PagadorCheckout;
  },
): Promise<ResultadoCheckoutPublico> {
  const response = await fetch(`${API_BASE_URL}/v1/publico/cardapio/${encodeURIComponent(publicId)}/checkout`, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) return lerErro(response, "Não foi possível enviar o pedido.");
  return await response.json() as ResultadoCheckoutPublico;
}

export async function obterPublicacaoCardapio(unidadeId: string): Promise<PublicacaoCardapio> {
  const response = await fetch(`${API_BASE_URL}/v1/admin/cardapio-publico/${encodeURIComponent(unidadeId)}`, {
    method: "GET",
    credentials: "include",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) return lerErro(response, "Não foi possível carregar o link público.");
  return await response.json() as PublicacaoCardapio;
}

export async function salvarPublicacaoCardapio(
  unidadeId: string,
  payload: { slug: string; publicada: boolean; versao: number },
): Promise<PublicacaoCardapio> {
  const response = await fetch(`${API_BASE_URL}/v1/admin/cardapio-publico/${encodeURIComponent(unidadeId)}`, {
    method: "PUT",
    credentials: "include",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) return lerErro(response, "Não foi possível atualizar a publicação do cardápio.");
  return await response.json() as PublicacaoCardapio;
}

export async function consultarStatusPedidoPublico(
  publicId: string,
  pedidoId: string,
): Promise<StatusPedidoPublico> {
  const response = await fetch(
    `${API_BASE_URL}/v1/publico/cardapio/${encodeURIComponent(publicId)}/pedidos/${encodeURIComponent(pedidoId)}`,
    { method: "GET", cache: "no-store", headers: { Accept: "application/json" } },
  );
  if (!response.ok) return lerErro(response, "Não foi possível consultar o pedido.");
  return await response.json() as StatusPedidoPublico;
}

export async function trocarFormaPedidoPublico(
  publicId: string,
  pedidoId: string,
  payload: {
    metodo_pagamento: string;
    momento_pagamento: string;
    idempotency_key: string;
    troco_para?: string;
    pagador?: PagadorCheckout;
  },
): Promise<ResultadoCheckoutPublico> {
  const response = await fetch(
    `${API_BASE_URL}/v1/publico/cardapio/${encodeURIComponent(publicId)}/pedidos/${encodeURIComponent(pedidoId)}/pagamento`,
    {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
  );
  if (!response.ok) return lerErro(response, "Não foi possível trocar a forma de pagamento.");
  return await response.json() as ResultadoCheckoutPublico;
}
