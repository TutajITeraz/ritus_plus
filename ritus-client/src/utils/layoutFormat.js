// Formatting of a layout analysis (ritus-server/layout_analysis.py) for the
// layout dialog: lengths come from the server in pixels of the original
// image and are shown in mm whenever the image's scale (px per mm) is known.

export const fmtLen = (px, ppm, unit, digits = 0) => {
  if (px == null || Number.isNaN(px)) return "–";
  if (unit === "mm" && ppm) return `${(px / ppm).toFixed(digits)} mm`;
  return `${Math.round(px)} px`;
};

const num = (px, ppm, unit, digits = 0) =>
  unit === "mm" && ppm ? (px / ppm).toFixed(digits) : String(Math.round(px));

export const unitLabel = (ppm, unit) => (unit === "mm" && ppm ? "mm" : "px");

// "21/209/21 mm"
export const fmtList = (list, ppm, unit) =>
  list && list.length ? `${list.map((v) => num(v, ppm, unit)).join("/")} ${unitLabel(ppm, unit)}` : "–";

export const yesNo = (v) => (v === true ? "Yes" : v === false ? "No" : "?");

export const RULING_LABELS = {
  ink: "ink",
  plummet: "plummet (lead point)",
};

// One row of the codicological layout table, in the columns of the
// eCatalogus-style description (see tests/layout_tests/Data_*.png).
export const codicologicalRow = (layout, imageName, ppm, unit) => {
  if (!layout || layout.empty) return null;
  const ws = layout.written_space;
  const textCols = layout.columns.filter((c) => c.kind === "text");
  const zones = (layout.zones || []).filter((z) => z.kind !== "heading");
  const hDist = layout.ruling.through_lines > 0 ? layout.distances_px.horizontal : [];
  const vDist = layout.distances_px.vertical;
  const method = layout.ruling.method
    ? `${RULING_LABELS[layout.ruling.method] || layout.ruling.method}${layout.ruling.color === "red" ? " (red)" : ""}`
    : "–";
  return {
    name: "",
    where: imageName || "",
    columns: zones.length > 1 ? zones.map((z) => z.n_text_columns).join(" / ") : String(layout.n_text_columns),
    lines: String(layout.lines_per_page),
    written: `${num(ws.height_px, ppm, unit)} ${unitLabel(ppm, unit)} x ${num(ws.width_px, ppm, unit)} ${unitLabel(ppm, unit)}`,
    method,
    hRuling: hDist.length > 1 ? fmtList(hDist, ppm, unit) : "–",
    vRuling: layout.vertical_rules.length > 2 ? textCols.map((c) => num(c.width_px, ppm, unit)).join("/") : "–",
    above: yesNo(layout.written_above_top_line),
    pricking: layout.pricking.detected ? "yes" : "–",
    comments: [
      vDist.length > 1 ? `Distance between all the vertical lines: ${fmtList(vDist, ppm, unit)}.` : "",
      layout.marginalia?.count
        ? `Marginal notes: ${layout.marginalia.count} (left ${layout.marginalia.left}, right ${layout.marginalia.right}).`
        : "",
      zones.length > 1 ? `Mixed layout in ${zones.length} parts (${zones.map((z) => z.n_text_columns).join(" / ")} text columns, top to bottom).` : "",
    ].filter(Boolean).join(" "),
  };
};

export const CODICOLOGICAL_COLUMNS = [
  ["name", "name"],
  ["where", "where in MS"],
  ["columns", "how many columns"],
  ["lines", "lines per page"],
  ["written", "written space max."],
  ["method", "ruling method"],
  ["hRuling", "distance between horizontal ruling"],
  ["vRuling", "distance between vertical ruling"],
  ["above", "written above the top line"],
  ["pricking", "pricking"],
  ["comments", "comments"],
];

export const rowToTsv = (row) =>
  [CODICOLOGICAL_COLUMNS.map(([, h]) => h).join("\t"), CODICOLOGICAL_COLUMNS.map(([k]) => row[k]).join("\t")].join("\n");

export const segLength = (seg) =>
  seg ? Math.hypot(seg[1][0] - seg[0][0], seg[1][1] - seg[0][1]) : 0;

// px/mm -> "31.5 px/cm"
export const fmtScale = (ppm) => (ppm ? `${(ppm * 10).toFixed(1)} px/cm` : "–");

// Layout-A_landense.png - the naming of the hand-made diagrams (the server
// uses the same rule, see layout_summary.safe_name).
export const safeName = (name) =>
  (String(name || "manuscript").trim().replace(/[\\/:*?"<>|\s]+/g, "_").replace(/^[._]+|[._]+$/g, "") || "manuscript");

export const schematicFilename = (manuscript, letter) => `Layout-${letter || "A"}_${safeName(manuscript)}.png`;
