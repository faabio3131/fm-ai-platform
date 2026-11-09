import { apiRequest } from "@/lib/api";

export type FiscalEnvironment = "homologation" | "production";

export interface FiscalWorkspaceResponse {
  tenant_id: string;
  unit_id: string;
  environment: FiscalEnvironment;
  summary: {
    outbound_documents: number;
    inbound_documents: number;
    manifestations: number;
    intake_captures: number;
    purchase_orders: number;
    receipts: number;
    financial_obligations: number;
    archive_entries: number;
    contingency_entries: number;
    products_pending_fiscal: number;
  };
  outbound: Array<{
    document_id: string;
    document_kind: string;
    state: string;
    access_key: string | null;
    protocol_reference: string | null;
    rejection_code: string | null;
    rejection_message: string | null;
    updated_at: string | null;
  }>;
  inbound: Array<{
    inbound_id: string;
    access_key: string;
    nsu: string | null;
    issuer_document: string | null;
    issuer_name: string | null;
    status: string;
    source: string;
    discovered_at: string | null;
    updated_at: string | null;
  }>;
  manifestations: Array<{
    manifestation_id: string;
    access_key: string;
    event_type: string;
    protocol_reference: string | null;
    occurred_at: string | null;
  }>;
  intake: Array<{
    capture_id: string;
    source: string;
    authority: string;
    status: string;
    media_type: string;
    last_error_code: string | null;
    captured_at: string | null;
    updated_at: string | null;
  }>;
  procurement: {
    orders: Array<{
      pedido_id: string;
      fornecedor_id: string;
      status: string;
      updated_at: string | null;
    }>;
    receipts: Array<{
      recebimento_id: string;
      pedido_id: string;
      inbound_id: string;
      access_key: string;
      status: string;
      confirmed_at: string | null;
    }>;
  };
  financial: Array<{
    obrigacao_id: string;
    fornecedor_id: string;
    pedido_id: string;
    recebimento_id: string;
    status: string;
    reconciliation: string;
    original_value: string;
    adjusted_value: string;
    balance: string;
    currency: string;
    created_at: string | null;
  }>;
  products_pending_fiscal: {
    available: boolean;
    items: Array<{
      product_id: string;
      name: string;
    }>;
  };
  contingency: Array<{
    entry_id: string;
    operation: string;
    status: string;
    attempt_count: number;
    available_at: string | null;
    last_error: string | null;
  }>;
  configuration: null | {
    configuration_id: string;
    provider: string;
    environment: string;
    enabled: boolean;
    homologated: boolean;
    homologation_evidence_reference: string | null;
    version: number;
    credential_roles: string[];
  };
  capabilities: {
    configure: boolean;
    certificate: boolean;
    cancel: boolean;
    inutilize: boolean;
    manifest: boolean;
    purchases_view: boolean;
    purchases_receive: boolean;
    archive_view: boolean;
  };
}

export interface FiscalArchiveResponse {
  environment: FiscalEnvironment;
  entries: Array<{
    entry_id: string;
    document_reference: string;
    kind: string;
    content_sha256: string;
    media_type: string;
    archived_at: string | null;
    retention_policy_id: string;
    retention_policy_version: number;
    retain_until: string | null;
  }>;
}

export async function getFiscalWorkspace(
  environment: FiscalEnvironment,
): Promise<FiscalWorkspaceResponse> {
  return apiRequest<FiscalWorkspaceResponse>(
    `/v1/admin/fiscal/workspace?environment=${environment}`,
    { credentials: "include" },
  );
}

export async function getFiscalArchive(
  environment: FiscalEnvironment,
): Promise<FiscalArchiveResponse> {
  return apiRequest<FiscalArchiveResponse>(
    `/v1/admin/fiscal/archive?environment=${environment}`,
    { credentials: "include" },
  );
}

export interface FiscalOperationResponse {
  status: string;
  request_id: string;
  provider: string;
  provider_request_id: string | null;
  event_protocol_reference: string | null;
  rejection_code: string | null;
  rejection_message: string | null;
}

export async function cancelFiscalDocument(
  accessKey: string,
  payload: {
    environment: FiscalEnvironment;
    authorization_protocol: string;
    justification: string;
  },
): Promise<FiscalOperationResponse> {
  return apiRequest<FiscalOperationResponse>(
    `/v1/admin/fiscal/documents/${encodeURIComponent(accessKey)}/cancel`,
    {
      method: "POST",
      credentials: "include",
      body: JSON.stringify(payload),
    },
  );
}

export async function inutilizeFiscalNumbers(payload: {
  environment: FiscalEnvironment;
  model: 55 | 65;
  series: number;
  first_number: number;
  last_number: number;
  justification: string;
}): Promise<FiscalOperationResponse> {
  return apiRequest<FiscalOperationResponse>("/v1/admin/fiscal/inutilizations", {
    method: "POST",
    credentials: "include",
    body: JSON.stringify(payload),
  });
}


export interface FiscalIssuerAddress {
  street: string;
  number: string;
  district: string;
  municipality_name: string;
  municipality_ibge_code: string;
  state_code: string;
  postal_code: string;
  complement: string | null;
}

export interface FiscalIssuerProfile {
  tenant_id: string;
  unit_id: string;
  environment: FiscalEnvironment;
  profile_id: string;
  version: number;
  cnpj: string;
  legal_name: string;
  trade_name: string | null;
  tax_regime: number;
  state_registration_number: string | null;
  state_registration_exempt: boolean;
  municipal_registration: string | null;
  primary_cnae: string;
  address: FiscalIssuerAddress;
  effective_from: string;
  effective_to: string | null;
}

export interface FiscalIssuerResponse {
  configured: boolean;
  tenant_id: string;
  unit_id: string;
  environment: FiscalEnvironment;
  profile: FiscalIssuerProfile | null;
}

export type RegisterFiscalIssuerPayload = {
  environment: FiscalEnvironment;
  cnpj: string;
  legal_name: string;
  trade_name: string | null;
  tax_regime: number;
  state_registration_number: string | null;
  state_registration_exempt: boolean;
  municipal_registration: string | null;
  primary_cnae: string;
  address: FiscalIssuerAddress;
};

export async function getFiscalIssuerProfile(
  environment: FiscalEnvironment,
): Promise<FiscalIssuerResponse> {
  return apiRequest<FiscalIssuerResponse>(
    `/v1/admin/fiscal/issuer-profile?environment=${environment}`,
    { credentials: "include" },
  );
}

export async function registerFiscalIssuerProfile(
  payload: RegisterFiscalIssuerPayload,
): Promise<FiscalIssuerResponse> {
  return apiRequest<FiscalIssuerResponse>(
    "/v1/admin/fiscal/issuer-profile",
    { method: "POST", credentials: "include", body: JSON.stringify(payload) },
  );
}


export async function reviseFiscalIssuerProfile(
  payload: RegisterFiscalIssuerPayload & { expected_version: number },
): Promise<FiscalIssuerResponse> {
  return apiRequest<FiscalIssuerResponse>(
    "/v1/admin/fiscal/issuer-profile/revisions",
    { method: "POST", credentials: "include", body: JSON.stringify(payload) },
  );
}
