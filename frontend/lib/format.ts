export function formatBytes(n: number) {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

const TOOL_LABELS: Record<string, string> = {
  search_patterns: "Looking up pattern",
  list_files: "Listing files",
  read_file: "Reading file",
  write_file: "Writing file",
  delete_file: "Deleting file",
  check_components: "Running checks",
  export_package: "Exporting",
};

export const toolLabel = (name: string) => TOOL_LABELS[name] ?? name;
