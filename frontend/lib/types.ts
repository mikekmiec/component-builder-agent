// Mirrors the backend's serialized shapes (backend/app/models.py and the
// events in backend/app/agent/loop.py). Keep the two in sync.

export type CheckIssue = {
  rule: string;
  severity: "error" | "warning";
  message: string;
  path: string;
  line: number | null;
};

/** A retrieved WAI-ARIA Authoring Practices passage a component cites. */
export type Source = {
  id: string;
  pattern: string;
  pattern_name: string;
  section: string;
  url: string;
};

export type ComponentStatus = {
  tag: string;
  component_path: string | null;
  demo_path: string | null;
  types_path: string | null;
  issues: CheckIssue[];
  sources: Source[];
};

export type WorkspaceFile = {
  path: string;
  content: string;
  bytes: number;
};

export type Export = {
  package_name: string;
  location: string;
  files: string[];
};

export type Workspace = {
  files: WorkspaceFile[];
  components: ComponentStatus[];
  error_count: number;
  exports: Export[];
};

export type TraceSummary = {
  status: string;
  model_calls: number;
  tool_calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  latency_ms: number;
};

export type ConfirmationRequest = {
  type: "confirmation_required";
  id: string;
  name: string;
  input: unknown;
  package_name: string;
  location: string;
  files: { path: string; bytes: number }[];
  problems: string[];
};

export type AgentEvent =
  | { type: "text_delta"; text: string }
  | { type: "text_reset" }
  | { type: "tool_call"; id: string; name: string; input: unknown; side_effect: string }
  | {
      type: "tool_result";
      id: string;
      name: string;
      ok: boolean;
      approved: boolean | null;
      preview: string;
      latency_ms: number;
    }
  | { type: "workspace"; workspace: Workspace }
  | ConfirmationRequest
  | { type: "error"; message: string }
  | { type: "turn_end"; status: string; trace: TraceSummary | null };

export type SessionView = {
  id: string;
  workspace: Workspace;
  pending_confirmation: ConfirmationRequest | null;
  traces: TraceSummary[];
};
