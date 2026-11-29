import { formatBytes } from "@/lib/format";
import type { ConfirmationRequest } from "@/lib/types";

/**
 * The human-in-the-loop gate. Nothing is written to disk until the user
 * presses Approve here; the backend enforces that, this card just asks.
 */
export function ConfirmationCard({
  request,
  busy,
  onDecide,
}: {
  request: ConfirmationRequest;
  busy: boolean;
  onDecide: (approved: boolean) => void;
}) {
  return (
    <section className="confirm" role="alertdialog" aria-labelledby="confirm-title">
      <h3 id="confirm-title">Approve this export?</h3>
      <p className="confirm-target">
        Writes package <code>{request.package_name || "(unnamed)"}</code> to{" "}
        <code>exports/{request.location}/</code>
      </p>
      <ul className="confirm-items">
        {request.files.map((f) => (
          <li key={f.path}>
            <code>{f.path}</code>
            <span className="price">{formatBytes(f.bytes)}</span>
          </li>
        ))}
      </ul>
      {request.problems.map((p) => (
        <p key={p} className="warn">
          This export will be refused: {p}.
        </p>
      ))}
      <div className="confirm-actions">
        <button className="btn-secondary" disabled={busy} onClick={() => onDecide(false)}>
          Decline
        </button>
        <button className="btn-primary" disabled={busy} onClick={() => onDecide(true)}>
          Approve and export
        </button>
      </div>
    </section>
  );
}
