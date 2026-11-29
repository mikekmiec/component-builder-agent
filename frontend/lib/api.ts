import type { AgentEvent, SessionView } from "./types";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, body.detail ?? res.statusText);
  }
  return res.json() as Promise<T>;
}

export async function createSession(): Promise<SessionView> {
  return json(await fetch(`${API_URL}/api/sessions`, { method: "POST" }));
}

export async function getSession(id: string): Promise<SessionView> {
  return json(await fetch(`${API_URL}/api/sessions/${id}`));
}

/**
 * POST and read the Server-Sent Events response. EventSource only does
 * GET, so this parses the stream from fetch directly.
 */
async function* postSSE(path: string, body: unknown, signal?: AbortSignal) {
  const res = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    const detail = await res.json().catch(() => ({}));
    throw new ApiError(res.status, detail.detail ?? res.statusText);
  }

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const data = frame
        .split("\n")
        .filter((line) => line.startsWith("data: "))
        .map((line) => line.slice(6))
        .join("\n");
      if (data) yield JSON.parse(data) as AgentEvent;
    }
  }
}

export function sendMessage(sessionId: string, text: string, signal?: AbortSignal) {
  return postSSE(`/api/sessions/${sessionId}/messages`, { text }, signal);
}

export function sendDecision(
  sessionId: string,
  toolUseId: string,
  approved: boolean,
  signal?: AbortSignal,
) {
  return postSSE(`/api/sessions/${sessionId}/confirmations/${toolUseId}`, { approved }, signal);
}
