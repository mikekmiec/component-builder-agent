import type { Workspace } from "./types";

/**
 * Model-written code runs only inside a sandboxed iframe:
 * - `sandbox="allow-scripts"` without `allow-same-origin` gives the frame an
 *   opaque origin, so it can't read this app's cookies, storage, or DOM
 * - no `allow-popups` or `allow-top-navigation`, so it can't open windows
 *   or navigate the app
 * - the CSP below blocks subresource requests (scripts, styles, images,
 *   fonts, fetch/XHR/WebSocket) and form submissions
 *
 * One gap no browser setting closes: a frame can always navigate itself
 * (`location = ...`, `<meta http-equiv=refresh>`, a link click), and that
 * navigation is a request. The checker blocks those patterns from export,
 * and `PreviewFrame` removes the frame if it leaves its document, so an
 * attacker's page can't stay up in the panel.
 */
const CSP = [
  "default-src 'none'",
  "script-src 'unsafe-inline'",
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "font-src data:",
  "form-action 'none'",
  "base-uri 'none'",
].join("; ");

// Keep file contents from closing the <script> element they're inlined into.
const inline = (code: string) => code.replace(/<\/(script)/gi, "<\\/$1");

export function previewDocument(workspace: Workspace, tag: string): string {
  const scripts = workspace.files
    // Only the .js files run; a .d.ts next to them is declarations for TypeScript users.
    .filter((f) => f.path.startsWith("components/") && f.path.endsWith(".js"))
    // One module per component, so an error in one doesn't stop the others.
    .map((f) => `<script type="module">\n${inline(f.content)}\n</script>`)
    .join("\n");
  const demo = workspace.files.find((f) => f.path === `demos/${tag}.html`)?.content ?? `<${tag}></${tag}>`;
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; padding: 20px; font: 15px/1.5 ui-sans-serif, system-ui, sans-serif; }
</style>
</head>
<body>
${demo}
${scripts}
</body>
</html>`;
}
