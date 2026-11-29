import { toolLabel } from "@/lib/format";
import type { ToolActivity } from "@/lib/useBuilderSession";

const STATUS_TEXT: Record<ToolActivity["status"], string> = {
  running: "…",
  ok: "done",
  error: "failed",
  declined: "declined",
  awaiting: "needs your approval",
};

/** What the agent did this turn, so its behavior is visible, not magic. */
export function ToolChips({ tools }: { tools: ToolActivity[] }) {
  if (tools.length === 0) return null;
  return (
    <ul className="tool-chips" aria-label="Agent actions">
      {tools.map((t) => (
        <li key={t.id} className={`chip chip-${t.status}`} title={t.preview}>
          <span className="chip-dot" aria-hidden />
          {toolLabel(t.name)} <span className="chip-status">{STATUS_TEXT[t.status]}</span>
        </li>
      ))}
    </ul>
  );
}
