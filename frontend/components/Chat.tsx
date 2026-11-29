"use client";

import { useEffect, useRef, useState } from "react";

import type { ChatEntry } from "@/lib/useBuilderSession";
import type { ConfirmationRequest } from "@/lib/types";

import { ConfirmationCard } from "./ConfirmationCard";
import { ToolChips } from "./ToolChips";

const SUGGESTIONS = [
  "A <toggle-switch> with a label slot, a `checked` attribute, and a change event.",
  "An accessible <tab-set> with three demo tabs.",
  "A <star-rating> from 1 to 5 that works with the keyboard.",
];

export function Chat({
  entries,
  pending,
  busy,
  ready,
  onSend,
  onDecide,
}: {
  entries: ChatEntry[];
  pending: ConfirmationRequest | null;
  busy: boolean;
  ready: boolean;
  onSend: (text: string) => void;
  onDecide: (approved: boolean) => void;
}) {
  const [draft, setDraft] = useState("");
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [entries, pending]);

  const submit = (text: string) => {
    const t = text.trim();
    if (!t || busy || pending || !ready) return;
    onSend(t);
    setDraft("");
  };

  return (
    <section className="chat">
      <div className="messages">
        {entries.length === 0 && (
          <div className="welcome">
            <h2>What are we building?</h2>
            <p>Describe a web component. The agent looks up the accessibility pattern, writes the element and a demo, checks them, and exports a package only when you approve.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button key={s} disabled={!ready} onClick={() => submit(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {entries.map((entry, i) =>
          entry.role === "user" ? (
            <div key={i} className="msg msg-user">
              {entry.text}
            </div>
          ) : (
            <div key={i} className="msg msg-assistant">
              <ToolChips tools={entry.tools} />
              {entry.text && <div className="msg-text">{entry.text}</div>}
              {!entry.text && !entry.error && busy && i === entries.length - 1 && (
                <div className="typing" aria-label="Builder is working">
                  <span />
                  <span />
                  <span />
                </div>
              )}
              {entry.error && <div className="msg-error">{entry.error}</div>}
              {entry.trace && (
                <div className="trace" title="Model calls, tool calls, latency, and cost for this turn">
                  {entry.trace.model_calls} model · {entry.trace.tool_calls} tools ·{" "}
                  {(entry.trace.latency_ms / 1000).toFixed(1)}s · ${entry.trace.cost_usd.toFixed(3)}
                </div>
              )}
            </div>
          ),
        )}

        {pending && <ConfirmationCard request={pending} busy={busy} onDecide={onDecide} />}
        <div ref={endRef} />
      </div>

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          submit(draft);
        }}
      >
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit(draft);
            }
          }}
          placeholder={pending ? "Approve or decline the export first" : "Ask for changes, or describe a component…"}
          disabled={!ready || !!pending}
          rows={2}
          maxLength={8000}
          aria-label="Message"
        />
        <button className="btn-primary" type="submit" disabled={!ready || busy || !!pending || !draft.trim()}>
          Send
        </button>
      </form>
    </section>
  );
}
