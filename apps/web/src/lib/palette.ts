// Colours used inside SVG graph canvases, where CSS variables cannot reach (edge markers). Keep in sync with theme.css.
export const EDGE = "#47766f";     // a designed dependency / a planned connection (selected lines turn accent via CSS)
export const ROUTE = "#5fa8a0";
export const BARRIER = "#c7503f";  // a path that must stay blocked
export const TEMPORAL = "#857c6b"; // order only
export const MEMBER = "#3b352a";   // host-to-network membership
export const GRID = "#241f16";
export const CANVAS = "#17150f";
export const LABEL = "#9a9284";

// Topology view (X-Team look): deep navy canvas, blue/purple accents, light-grey wires. Keep in sync with .topo in theme.css.
export const TOPO_CANVAS = "#141a33";
export const TOPO_GRID = "#232b4f";
export const TOPO_WIRE = "#a9b0c4";  // gateway-to-zone and secondary-membership links
export const TOPO_LINK = "#8f8cff";  // a planned host-to-host connection
