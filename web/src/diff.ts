import type { JsonObject } from "./types";

export interface DiffLine {
  kind: "context" | "added" | "removed";
  text: string;
  key: string;
}

export function diffJson(before: JsonObject, after: JsonObject): DiffLine[] {
  const left = JSON.stringify(before, null, 2).split("\n");
  const right = JSON.stringify(after, null, 2).split("\n");
  const lines: DiffLine[] = [];
  const length = Math.max(left.length, right.length);
  for (let index = 0; index < length; index += 1) {
    const oldLine = left[index];
    const newLine = right[index];
    if (oldLine === newLine && oldLine !== undefined) {
      lines.push({ kind: "context", text: oldLine, key: `c-${index}` });
      continue;
    }
    if (oldLine !== undefined) {
      lines.push({ kind: "removed", text: oldLine, key: `r-${index}-${oldLine}` });
    }
    if (newLine !== undefined) {
      lines.push({ kind: "added", text: newLine, key: `a-${index}-${newLine}` });
    }
  }
  return lines;
}
