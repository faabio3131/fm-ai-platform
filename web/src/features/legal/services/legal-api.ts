"use client";

import { API_BASE_URL } from "@/lib/api";

export type LegalDocumentType = "terms" | "privacy" | "dpa" | "refund" | "cookies";

export interface LegalDocumentMetadata {
  document_type: LegalDocumentType;
  version: string;
  effective_at: string;
  expires_at: string | null;
  sha256: string;
  public_path: string;
  acceptance_action: "accepted" | "acknowledged" | "incorporated";
}

export interface LegalDocumentDetail extends LegalDocumentMetadata {
  content: string;
}

export async function getActiveLegalDocuments(): Promise<LegalDocumentMetadata[]> {
  const response = await fetch(API_BASE_URL + "/v1/public/legal/documents", {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error("legal_documents_unavailable");
  }
  const payload = (await response.json()) as { documents: LegalDocumentMetadata[] };
  return payload.documents;
}

export async function getLegalDocument(
  documentType: LegalDocumentType,
): Promise<LegalDocumentDetail> {
  const response = await fetch(
    API_BASE_URL + "/v1/public/legal/documents/" + encodeURIComponent(documentType),
    {
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      headers: { Accept: "application/json" },
    },
  );
  if (!response.ok) {
    throw new Error("legal_document_unavailable");
  }
  return (await response.json()) as LegalDocumentDetail;
}

export interface LegalPendingDocument {
  document_type: LegalDocumentType;
  version: string;
  sha256: string;
  public_path: string;
  acceptance_action: "accepted" | "acknowledged" | "incorporated";
}

export interface LegalAcceptanceStatus {
  enforced: boolean;
  required: boolean;
  blocked: boolean;
  pending: LegalPendingDocument[];
}

export async function getLegalAcceptanceStatus(): Promise<LegalAcceptanceStatus> {
  const response = await fetch(API_BASE_URL + "/v1/legal/acceptance", {
    method: "GET",
    credentials: "include",
    cache: "no-store",
    headers: { Accept: "application/json" },
  });
  if (!response.ok) {
    throw new Error("legal_acceptance_unavailable");
  }
  return (await response.json()) as LegalAcceptanceStatus;
}

export async function acceptLegalDocuments(
  pending: LegalPendingDocument[],
): Promise<LegalAcceptanceStatus> {
  const legalDocuments = Object.fromEntries(
    pending.map((document) => [
      document.document_type,
      { version: document.version, sha256: document.sha256 },
    ]),
  );
  const response = await fetch(API_BASE_URL + "/v1/legal/acceptance", {
    method: "POST",
    credentials: "include",
    cache: "no-store",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ accepted: true, legal_documents: legalDocuments }),
  });
  if (!response.ok) {
    throw new Error("legal_acceptance_rejected");
  }
  return (await response.json()) as LegalAcceptanceStatus;
}
