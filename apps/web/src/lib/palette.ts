// Colours used inside SVG graph canvases, where CSS variables cannot reach (edge markers). Keep in sync with theme.css.
export const EDGE = "#6f8299";     // a designed dependency / a planned connection (selected lines turn accent via CSS)
export const ROUTE = "#2563c9";
export const BARRIER = "#c0392b";  // a path that must stay blocked
export const TEMPORAL = "#7f8993"; // order only
export const MEMBER = "#d4d9df";   // host-to-network membership
export const GRID = "#e3e6ea";
export const CANVAS = "#f6f7f9";
export const LABEL = "#566069";
/** One vocabulary of status colours for every graph: good, needs attention, bad, nothing to say. */
export type Tone = "ok" | "warn" | "err" | "muted";
export const TONE_COLOR: Record<Tone, string> = { ok: "#1f8a5b", warn: "#b7791f", err: "#c0392b", muted: "#7f8993" };
