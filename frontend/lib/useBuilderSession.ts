"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, createSession, getSession, sendDecision, sendMessage } from "./api";
import type { AgentEvent, ConfirmationRequest, TraceSummary, Workspace } from "./types";

export type ToolActivity = {
  id: string;
  name: string;
  status: "running" | "ok" | "error" | "declined" | "awaiting";
  preview?: string;
  latencyMs?: number;
};

export type ChatEntry =
  | { role: "user"; text: string }
  | { role: "assistant"; text: string; tools: ToolActivity[]; trace?: TraceSummary; error?: string };

const EMPTY_WORKSPACE: Workspace = { files: [], components: [], error_count: 0, exports: [] };

/** Session state for one building conversation, driven by the SSE events. */
export function useBuilderSession() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [entries, setEntries] = useState<ChatEntry[]>([]);
  const [workspace, setWorkspace] = useState<Workspace>(EMPTY_WORKSPACE);
  const [pending, setPending] = useState<ConfirmationRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Where the current model step's text starts, so a `text_reset` (the
  // backend re-issuing a step) drops only that step's text.
  const stepStart = useRef(0);

  useEffect(() => {
    createSession()
      .then((s) => {
        setSessionId(s.id);
        setWorkspace(s.workspace);
      })
      .catch(() => setError("Can't reach the builder backend. Is it running on port 8000?"));
  }, []);

  const updateAssistant = useCallback((fn: (e: Extract<ChatEntry, { role: "assistant" }>) => void) => {
    setEntries((prev) => {
      const next = [...prev];
      const last = next[next.length - 1];
      if (last?.role !== "assistant") return prev;
      const copy = { ...last, tools: [...last.tools] };
      fn(copy);
      next[next.length - 1] = copy;
      return next;
    });
  }, []);

  const apply = useCallback(
    (event: AgentEvent) => {
      switch (event.type) {
        case "text_delta":
          updateAssistant((a) => {
            a.text += event.text;
          });
          break;
        case "text_reset":
          updateAssistant((a) => {
            a.text = a.text.slice(0, stepStart.current);
          });
          break;
        case "tool_call":
          updateAssistant((a) => {
            stepStart.current = a.text.length;
            if (!a.tools.some((t) => t.id === event.id)) {
              a.tools.push({ id: event.id, name: event.name, status: "running" });
            }
          });
          break;
        case "tool_result":
          updateAssistant((a) => {
            const status = event.approved === false ? "declined" : event.ok ? "ok" : "error";
            const tool = { id: event.id, name: event.name, status, preview: event.preview, latencyMs: event.latency_ms } as ToolActivity;
            const i = a.tools.findIndex((t) => t.id === event.id);
            if (i >= 0) a.tools[i] = tool;
            else a.tools.push(tool);
          });
          break;
        case "workspace":
          setWorkspace(event.workspace);
          break;
        case "confirmation_required":
          setPending(event);
          updateAssistant((a) => {
            const i = a.tools.findIndex((t) => t.id === event.id);
            if (i >= 0) a.tools[i] = { ...a.tools[i], status: "awaiting" };
          });
          break;
        case "error":
          updateAssistant((a) => {
            a.error = event.message;
          });
          break;
        case "turn_end":
          updateAssistant((a) => {
            if (event.trace) a.trace = event.trace;
          });
          break;
      }
    },
    [updateAssistant],
  );

  /**
   * Re-read the session from the server, which holds the real state. Used
   * when a stream fails or ends early, so the UI can't drift from it: a
   * failed decision request leaves the export pending on the server, and a
   * dropped stream may have committed work the client never heard about.
   */
  const resync = useCallback(async () => {
    if (!sessionId) return;
    try {
      const view = await getSession(sessionId);
      setWorkspace(view.workspace);
      setPending(view.pending_confirmation);
    } catch {
      // Still unreachable: the error already shown stands, and the next
      // action will try again.
    }
  }, [sessionId]);

  const run = useCallback(
    async (events: AsyncGenerator<AgentEvent>) => {
      setBusy(true);
      setError(null);
      stepStart.current = 0;
      setEntries((prev) => [...prev, { role: "assistant", text: "", tools: [] }]);
      let finished = false;
      try {
        for await (const event of events) {
          apply(event);
          if (event.type === "turn_end") finished = event.status !== "error" && event.status !== "rejected";
        }
        if (!finished) throw new Error("stream ended early");
      } catch (e) {
        const message = e instanceof ApiError ? e.message : "Connection to the builder was lost.";
        updateAssistant((a) => {
          a.error ??= message;
        });
        await resync();
      } finally {
        setBusy(false);
      }
    },
    [apply, updateAssistant, resync],
  );

  const send = useCallback(
    async (text: string) => {
      if (!sessionId || busy || pending) return;
      setEntries((prev) => [...prev, { role: "user", text }]);
      await run(sendMessage(sessionId, text));
    },
    [sessionId, busy, pending, run],
  );

  const decide = useCallback(
    async (approved: boolean) => {
      if (!sessionId || !pending || busy) return;
      const id = pending.id;
      // Hide the card while the decision runs. If the request fails, `run`
      // resyncs and the server's still-pending export brings the card back.
      setPending(null);
      await run(sendDecision(sessionId, id, approved));
    },
    [sessionId, pending, busy, run],
  );

  return { ready: sessionId !== null, entries, workspace, pending, busy, error, send, decide };
}
