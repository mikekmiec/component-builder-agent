"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { previewDocument } from "@/lib/preview";
import type { ComponentStatus, Source, Workspace } from "@/lib/types";

type View = "preview" | "code";

function Checks({ status }: { status: ComponentStatus }) {
  if (status.issues.length === 0) {
    return <p className="checks-ok">All checks pass</p>;
  }
  return (
    <ul className="checks" aria-label="Check results">
      {status.issues.map((issue, i) => (
        <li key={i} className={`check check-${issue.severity}`}>
          <span className="check-sev">{issue.severity}</span>
          <span>
            {issue.message}
            <span className="check-loc">
              {" "}
              {issue.path}
              {issue.line != null && `:${issue.line}`} · {issue.rule}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The APG passages the component cites, linked to the guide. */
function Sources({ sources }: { sources: Source[] }) {
  if (sources.length === 0) {
    return <p className="sources-none">No pattern guidance cited.</p>;
  }
  return (
    <ul className="sources" aria-label="Pattern sources">
      {sources.map((s) => (
        <li key={s.id}>
          <a href={s.url} target="_blank" rel="noopener noreferrer">
            {s.pattern_name}: {s.section}
          </a>{" "}
          <span className="check-loc">{s.id}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The sandboxed preview. The first load is our document; any later load means
 * the frame navigated itself away from it (the one request the CSP can't
 * block). The frame is then removed rather than reloaded, since reloading
 * would rerun the code and navigate again.
 */
function PreviewFrame({ title, srcDoc }: { title: string; srcDoc: string }) {
  const loads = useRef(0);
  const [navigatedAway, setNavigatedAway] = useState(false);

  if (navigatedAway) {
    return (
      <div className="preview preview-blocked" role="alert">
        <p>
          <strong>Preview stopped.</strong> This component tried to navigate away from the
          preview, which isn't allowed. Ask the builder to remove the navigation.
        </p>
      </div>
    );
  }
  return (
    <iframe
      className="preview"
      title={title}
      sandbox="allow-scripts"
      srcDoc={srcDoc}
      onLoad={() => {
        loads.current += 1;
        if (loads.current > 1) setNavigatedAway(true);
      }}
    />
  );
}

/** The live workspace: a sandboxed preview, the code, and the checks. */
export function WorkspacePanel({ workspace }: { workspace: Workspace }) {
  const tags = workspace.components.map((c) => c.tag);
  const [selected, setSelected] = useState<string | null>(null);
  const [view, setView] = useState<View>("preview");

  // Follow the newest component unless the user picked one that still exists.
  useEffect(() => {
    if (!selected || !tags.includes(selected)) setSelected(tags[tags.length - 1] ?? null);
  }, [tags.join(","), selected]); // eslint-disable-line react-hooks/exhaustive-deps

  const status = workspace.components.find((c) => c.tag === selected);
  const srcDoc = useMemo(
    () => (selected ? previewDocument(workspace, selected) : ""),
    [workspace, selected],
  );

  if (!status) {
    return (
      <aside className="panel panel-empty">
        <p>Your components will build here as the agent works.</p>
      </aside>
    );
  }

  const files = [status.component_path, status.types_path, status.demo_path]
    .filter((p): p is string => p !== null)
    .map((p) => workspace.files.find((f) => f.path === p)!)
    .filter(Boolean);
  const errors = status.issues.filter((i) => i.severity === "error").length;
  const warnings = status.issues.length - errors;

  return (
    <aside className="panel" aria-live="polite">
      <header className="panel-header">
        {tags.length > 1 ? (
          <div className="tabs" role="tablist" aria-label="Components">
            {tags.map((t) => (
              <button
                key={t}
                role="tab"
                aria-selected={t === selected}
                className={t === selected ? "tab tab-on" : "tab"}
                onClick={() => setSelected(t)}
              >
                &lt;{t}&gt;
              </button>
            ))}
          </div>
        ) : (
          <h2>&lt;{status.tag}&gt;</h2>
        )}
        <div className="panel-meta">
          <span className={errors ? "pill pill-error" : "pill pill-ok"}>
            {errors ? `${errors} error${errors > 1 ? "s" : ""}` : "no errors"}
          </span>
          {warnings > 0 && (
            <span className="pill pill-warn">
              {warnings} warning{warnings > 1 ? "s" : ""}
            </span>
          )}
          <div className="segmented" role="group" aria-label="View">
            <button aria-pressed={view === "preview"} onClick={() => setView("preview")}>
              Preview
            </button>
            <button aria-pressed={view === "code"} onClick={() => setView("code")}>
              Code
            </button>
          </div>
        </div>
      </header>

      {view === "preview" ? (
        // Keyed on the document, so every new preview starts a fresh load count.
        <PreviewFrame key={srcDoc} title={`Preview of ${status.tag}`} srcDoc={srcDoc} />
      ) : (
        <div className="code">
          {files.map((f) => (
            <section key={f.path}>
              <h3 className="code-path">{f.path}</h3>
              <pre>
                <code>{f.content}</code>
              </pre>
            </section>
          ))}
        </div>
      )}

      <h3 className="section-title">Checks</h3>
      <Checks status={status} />

      {status.component_path && (
        <>
          <h3 className="section-title">Follows (WAI-ARIA Authoring Practices)</h3>
          <Sources sources={status.sources} />
        </>
      )}

      {workspace.exports.length > 0 && (
        <footer className="exports">
          {workspace.exports.map((e) => (
            <p key={e.location}>
              Exported <code>{e.package_name}</code> · {e.files.length} files to{" "}
              <code>exports/{e.location}/</code>
            </p>
          ))}
        </footer>
      )}
    </aside>
  );
}
