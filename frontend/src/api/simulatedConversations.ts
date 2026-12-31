import { API_BASE_URL } from "./client";

export type SimulatedSpeaker = "supervisor_sim" | "assistant";

export type SimulatedConversationTurn = {
  id: string;
  conversation_id: string;
  turn_index: number;
  speaker: SimulatedSpeaker;
  content: string;
  elapsed_ms: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
  tokens_per_second: number | null;
  tools_used: unknown[];
  raw_usage: Record<string, unknown> | null;
  created_at: string;
};

export type SimulatedConversationFeedback = {
  id: string;
  conversation_id: string;
  turn_index: number | null;
  author: string;
  verdict: string | null;
  note: string;
  created_at: string;
};

export type SimulatedConversationSummary = {
  id: string;
  external_id: string | null;
  workspace_id: string | null;
  title: string;
  subject: string | null;
  branch_ref: string | null;
  model_id: string | null;
  simulator_model: string | null;
  status: string;
  metadata: Record<string, unknown>;
  turn_count: number;
  feedback_count: number;
  created_at: string;
  updated_at: string;
};

export type SimulatedConversationDetail = SimulatedConversationSummary & {
  turns: SimulatedConversationTurn[];
  feedback: SimulatedConversationFeedback[];
};

export type SimulatedConversationFeedbackCreate = {
  turn_index?: number | null;
  author?: string;
  verdict?: string | null;
  note: string;
};

function withWorkspaceQuery(path: string, workspaceId?: string | null): string {
  const params = new URLSearchParams();
  if (workspaceId && workspaceId.trim()) {
    params.set("workspace_id", workspaceId.trim());
  }
  const query = params.toString();
  return `${API_BASE_URL}${path}${query ? `?${query}` : ""}`;
}

export async function listSimulatedConversations(
  workspaceId?: string | null
): Promise<SimulatedConversationSummary[]> {
  const response = await fetch(withWorkspaceQuery("/ai/simulated-conversations", workspaceId));
  if (!response.ok) {
    throw new Error(`Simulated conversations list failed with ${response.status}`);
  }
  return response.json() as Promise<SimulatedConversationSummary[]>;
}

export async function getSimulatedConversation(
  conversationId: string,
  workspaceId?: string | null
): Promise<SimulatedConversationDetail> {
  const response = await fetch(
    withWorkspaceQuery(`/ai/simulated-conversations/${encodeURIComponent(conversationId)}`, workspaceId)
  );
  if (!response.ok) {
    throw new Error(`Simulated conversation fetch failed with ${response.status}`);
  }
  return response.json() as Promise<SimulatedConversationDetail>;
}

export async function addSimulatedConversationFeedback(
  conversationId: string,
  payload: SimulatedConversationFeedbackCreate,
  workspaceId?: string | null
): Promise<SimulatedConversationFeedback> {
  const response = await fetch(
    withWorkspaceQuery(
      `/ai/simulated-conversations/${encodeURIComponent(conversationId)}/feedback`,
      workspaceId
    ),
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    throw new Error(`Simulated conversation feedback failed with ${response.status}`);
  }
  return response.json() as Promise<SimulatedConversationFeedback>;
}
