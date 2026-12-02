import { API_BASE_URL } from "./client";

export type ConsultActionOutcome = {
  status: string;
  code?: string | null;
  consult_id?: string | null;
  reason?: string | null;
  offending?: string[];
  answer_id?: string | null;
};

export type ConsultAnswerRead = {
  status: string;
  consult_id: string;
  untrusted?: boolean;
  model?: string | null;
  answer_sha256?: string | null;
  text?: string;
  next_offset?: number | null;
  note?: string;
};

export async function approveConsult(consultId: string, packetSha256: string): Promise<ConsultActionOutcome> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/approve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ packet_sha256: packetSha256 }),
  });
  return response.json() as Promise<ConsultActionOutcome>;
}

export async function editConsult(consultId: string, question: string, context: string = ""): Promise<ConsultActionOutcome> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, context }),
  });
  return response.json() as Promise<ConsultActionOutcome>;
}

export async function rejectConsult(consultId: string): Promise<ConsultActionOutcome> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/reject`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  return response.json() as Promise<ConsultActionOutcome>;
}

export async function fetchConsultAnswer(consultId: string, offset: number = 0): Promise<ConsultAnswerRead> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/answer?offset=${offset}`);
  return response.json() as Promise<ConsultAnswerRead>;
}

export type ConsultFeedbackOutcome = {
  status: string;
  feedback_id?: string;
  consult_id: string;
  verdict?: "accepted" | "rejected" | null;
  note?: string | null;
  trigger_codes?: string[];
  created_at?: string;
};

export async function submitConsultFeedback(
  consultId: string,
  verdict: "accepted" | "rejected",
  note?: string,
  workspaceId?: string
): Promise<ConsultFeedbackOutcome> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ verdict, note: note || null, workspace_id: workspaceId || null }),
  });
  return response.json() as Promise<ConsultFeedbackOutcome>;
}

export async function fetchConsultFeedback(consultId: string): Promise<ConsultFeedbackOutcome> {
  const response = await fetch(`${API_BASE_URL}/ai/consult/${consultId}/feedback`);
  return response.json() as Promise<ConsultFeedbackOutcome>;
}

export type EngineeringHeuristicItem = {
  id: string;
  source: "builtin" | "consult";
  title: string;
  domain: string;
  situation_tags: string[];
  summary: string;
  checklist: string[];
  verdict?: string;
};

export type EngineeringHeuristicsResponse = {
  query: string;
  domain: string | null;
  workspace_id: string | null;
  count: number;
  builtin_count: number;
  consult_count: number;
  items: EngineeringHeuristicItem[];
};

export async function fetchEngineeringHeuristics(params: {
  query?: string;
  domain?: string;
  workspaceId?: string | null;
  limit?: number;
}): Promise<EngineeringHeuristicsResponse> {
  const search = new URLSearchParams();
  if (params.query?.trim()) {
    search.set("query", params.query.trim());
  }
  if (params.domain && params.domain !== "all") {
    search.set("domain", params.domain);
  }
  if (params.workspaceId) {
    search.set("workspace_id", params.workspaceId);
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  const qs = search.toString();
  const response = await fetch(`${API_BASE_URL}/ai/consult/heuristics${qs ? `?${qs}` : ""}`);
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return response.json() as Promise<EngineeringHeuristicsResponse>;
}
