"use client";

import { Chat } from "@/components/Chat";
import { WorkspacePanel } from "@/components/WorkspacePanel";
import { useBuilderSession } from "@/lib/useBuilderSession";

export default function Home() {
  const s = useBuilderSession();
  return (
    <main className="app">
      <header className="topbar">
        <h1>Component Builder</h1>
        <span className="topbar-note">Previews run sandboxed · exports need your approval</span>
      </header>
      {s.error && <div className="banner">{s.error}</div>}
      <div className="layout">
        <Chat
          entries={s.entries}
          pending={s.pending}
          busy={s.busy}
          ready={s.ready}
          onSend={s.send}
          onDecide={s.decide}
        />
        <WorkspacePanel workspace={s.workspace} />
      </div>
    </main>
  );
}
