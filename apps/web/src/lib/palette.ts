// Colours used inside SVG graph canvases, where CSS variables cannot reach (edge markers). Keep in sync with theme.css.
export const EDGE = "#6f8299";     // a designed dependency / a planned connection (selected lines turn accent via CSS)
export const ROUTE = "#2563c9";
export const BARRIER = "#c0392b";  // a path that must stay blocked
export const TEMPORAL = "#7f8993"; // order only
export const MEMBER = "#d4d9df";   // host-to-network membership
export const GRID = "#e3e6ea";
export const CANVAS = "#f6f7f9";
export const LABEL = "#566069";

// Topology view (X-Team look): deep navy canvas, blue/purple accents, light-grey wires. Keep in sync with .topo in theme.css.
export const TOPO_CANVAS = "#141a33";
export const TOPO_GRID = "#232b4f";
export const TOPO_WIRE = "#a9b0c4";  // gateway-to-zone and secondary-membership links
export const TOPO_BARRIER = "#ff7a86"; // a path that must stay blocked, on navy
export const TOPO_LINK = "#8f8cff";  // a planned host-to-host connection
