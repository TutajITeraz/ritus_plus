import {
  Dialog,
  Portal,
  CloseButton,
  Box,
  Flex,
  Stack,
  HStack,
  Text,
  Input,
  Button,
  Checkbox,
  Spinner,
  Table,
  Badge,
  Group,
} from "@chakra-ui/react";
import { useEffect, useMemo, useState, useCallback } from "react";
import PropTypes from "prop-types";
import { analyzeImageLayout, fetchImageLayout, saveImageScale, downloadServerFile } from "../apiUtils";
import LayoutSchematic from "./LayoutSchematic";
import { toaster } from "@/components/ui/toaster";
import {
  fmtLen,
  fmtScale,
  codicologicalRow,
  CODICOLOGICAL_COLUMNS,
  rowToTsv,
  yesNo,
  schematicFilename,
} from "../utils/layoutFormat";

const LAYERS = [
  ["page", "Leaf", "#ecc94b"],
  ["written", "Written space", "#38a169"],
  ["zones", "Zones", "#00b5d8"],
  ["columns", "Columns", "#3182ce"],
  ["lines", "Lines", "#dd6b20"],
  ["rules", "Vertical lines", "#e53e3e"],
  ["pricking", "Pricking", "#d53f8c"],
  ["marginalia", "Marginalia", "#b83280"],
];
const COLOR = Object.fromEntries(LAYERS.map(([k, , c]) => [k, c]));

const parsePos = (s) => {
  const v = parseFloat(String(s ?? "").replace(",", "."));
  return Number.isFinite(v) && v > 0 ? v : null;
};

const pts = (poly) => poly.map((p) => p.join(",")).join(" ");

const Overlay = ({ layout, layers, k }) => {
  if (!layout || layout.empty) return null;
  const sw = 2 * k;
  // a page with several layouts (prose, a table, ...) has columns per zone
  const zones = layout.zones?.length ? layout.zones : [{ columns: layout.columns }];
  const columns = zones.flatMap((z) => z.columns);
  return (
    <g fill="none">
      {layers.page && <polygon points={pts(layout.page.polygon)} stroke={COLOR.page} strokeWidth={sw * 1.5} />}
      {layers.written && (
        <polygon points={pts(layout.written_space.polygon)} stroke={COLOR.written} strokeWidth={sw} fill={COLOR.written} fillOpacity={0.06} />
      )}
      {layers.zones &&
        zones.length > 1 &&
        zones.map((z, i) => (
          <polygon
            key={`z${i}`}
            points={pts(z.polygon)}
            stroke={COLOR.zones}
            strokeWidth={sw * 1.6}
            strokeDasharray={`${12 * k} ${6 * k}`}
          />
        ))}
      {layers.columns &&
        columns.map((c, i) => (
          <polygon
            key={i}
            points={pts(c.polygon)}
            stroke={c.kind === "text" ? COLOR.columns : "#805ad5"}
            strokeWidth={sw}
            strokeDasharray={c.kind === "text" ? undefined : `${6 * k} ${4 * k}`}
            fill={c.kind === "text" ? COLOR.columns : "#805ad5"}
            fillOpacity={0.07}
          />
        ))}
      {layers.lines &&
        layout.lines.map((l) => (
          <line
            key={l.k}
            x1={l.points[0][0]}
            y1={l.points[0][1]}
            x2={l.points[1][0]}
            y2={l.points[1][1]}
            stroke={l.through ? "#c53030" : COLOR.lines}
            strokeWidth={l.through ? sw * 1.4 : sw * 0.8}
            strokeOpacity={l.written ? 0.95 : 0.45}
            strokeDasharray={l.written ? undefined : `${5 * k} ${4 * k}`}
          />
        ))}
      {layers.rules &&
        layout.vertical_rules.map((v, i) => (
          <line
            key={i}
            x1={v.points[0][0]}
            y1={v.points[0][1]}
            x2={v.points[1][0]}
            y2={v.points[1][1]}
            stroke={v.source === "ruled" ? COLOR.rules : "#ed8936"}
            strokeWidth={sw}
            strokeDasharray={v.source === "ruled" ? undefined : `${8 * k} ${5 * k}`}
          />
        ))}
      {layers.marginalia &&
        (layout.marginalia?.items || []).map((m, i) => (
          <polygon key={`m${i}`} points={pts(m.polygon)} stroke={COLOR.marginalia} strokeWidth={sw * 1.5} fill={COLOR.marginalia} fillOpacity={0.1} />
        ))}
      {layers.pricking &&
        layout.pricking.points.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={6 * k} stroke={COLOR.pricking} strokeWidth={sw} />)}
    </g>
  );
};

Overlay.propTypes = { layout: PropTypes.object, layers: PropTypes.object, k: PropTypes.number };

const KV = ({ rows }) => (
  <Table.Root size="sm" variant="outline">
    <Table.Body>
      {rows.map(([k, v]) => (
        <Table.Row key={k}>
          <Table.Cell fontWeight="semibold" w="45%" color="gray.700">{k}</Table.Cell>
          <Table.Cell>{v}</Table.Cell>
        </Table.Row>
      ))}
    </Table.Body>
  </Table.Root>
);

KV.propTypes = { rows: PropTypes.array };

const LayoutAnalysisDialog = ({ open, onClose, image, onOpenPhotogrammetry, refreshKey, onScaleSaved }) => {
  const [payload, setPayload] = useState(null);
  const [busy, setBusy] = useState(false);
  const [unit, setUnit] = useState("mm");
  const [layers, setLayers] = useState(Object.fromEntries(LAYERS.map(([k]) => [k, true])));
  const [k, setK] = useState(1);
  const [svgEl, setSvgEl] = useState(null);
  const [wMm, setWMm] = useState("");
  const [hMm, setHMm] = useState("");
  const [savingSize, setSavingSize] = useState(false);
  const [downloading, setDownloading] = useState(false);

  const layout = payload?.layout;
  const ppm = payload?.px_per_mm || null;
  const effUnit = ppm ? unit : "px";

  const runAnalysis = useCallback(async () => {
    if (!image) return;
    setBusy(true);
    try {
      setPayload(await analyzeImageLayout(image.id));
    } catch (e) {
      toaster.create({ title: "Layout analysis", description: e.message, type: "error" });
    } finally {
      setBusy(false);
    }
  }, [image]);

  // load the stored analysis; analyse when there is none yet
  useEffect(() => {
    if (!open || !image) return;
    let cancelled = false;
    setBusy(true);
    fetchImageLayout(image.id)
      .then((p) => {
        if (cancelled) return;
        if (p.layout) {
          setPayload(p);
          setBusy(false);
        } else {
          runAnalysis();
        }
      })
      .catch((e) => {
        if (!cancelled) {
          toaster.create({ title: "Layout analysis", description: e.message, type: "error" });
          setBusy(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, image, refreshKey, runAnalysis]);

  useEffect(() => {
    setWMm(payload?.phys_width_mm ? String(+payload.phys_width_mm.toFixed(1)) : "");
    setHMm(payload?.phys_height_mm ? String(+payload.phys_height_mm.toFixed(1)) : "");
  }, [payload]);

  const W = layout?.image?.width || 1;
  const H = layout?.image?.height || 1;
  useEffect(() => {
    if (!svgEl) return;
    const update = () => {
      const r = svgEl.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) setK(Math.max(W / r.width, H / r.height));
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(svgEl);
    return () => ro.disconnect();
  }, [svgEl, W, H]);

  const row = useMemo(() => codicologicalRow(layout, image?.name, ppm, effUnit), [layout, image, ppm, effUnit]);

  // Leaf size typed in by hand: the scale follows from the detected leaf.
  const manualPpm = useMemo(() => {
    if (!layout || layout.empty) return null;
    const w = parsePos(wMm);
    const h = parsePos(hMm);
    const v = [w && layout.page.width_px / w, h && layout.page.height_px / h].filter(Boolean);
    return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
  }, [layout, wMm, hMm]);

  const applyManualSize = async () => {
    if (!manualPpm) return;
    setSavingSize(true);
    try {
      const res = await saveImageScale(image.id, {
        phys_width_mm: parsePos(wMm) ?? layout.page.width_px / manualPpm,
        phys_height_mm: parsePos(hMm) ?? layout.page.height_px / manualPpm,
        px_per_mm: manualPpm,
        scale_source: "manual",
        apply_to_project: true,
      });
      setPayload((p) => ({ ...p, px_per_mm: res.px_per_mm, scale_source: "image", phys_width_mm: res.phys_width_mm, phys_height_mm: res.phys_height_mm }));
      setUnit("mm");
      onScaleSaved?.(res);
      toaster.create({ title: "Leaf size saved", description: fmtScale(res.px_per_mm), type: "success", duration: 3000 });
    } catch (e) {
      toaster.create({ title: "Save failed", description: e.message, type: "error" });
    } finally {
      setSavingSize(false);
    }
  };

  const copyTsv = async () => {
    if (!row) return;
    try {
      await navigator.clipboard.writeText(rowToTsv(row));
      toaster.create({ title: "Copied", description: "Table row copied (tab-separated).", type: "success", duration: 2000 });
    } catch {
      toaster.create({ title: "Copy failed", type: "error" });
    }
  };

  const L = (px, d = 0) => fmtLen(px, ppm, effUnit, d);

  const letter = payload?.group || "A";
  const fileName = schematicFilename(payload?.manuscript, letter);
  const downloadSchematic = async () => {
    setDownloading(true);
    try {
      await downloadServerFile(`/api/images/${image.id}/layout/schematic.png`, fileName);
    } catch (e) {
      toaster.create({ title: "Download failed", description: e.message, type: "error" });
    } finally {
      setDownloading(false);
    }
  };
  const zones = layout?.zones || [];

  const measurements = layout && !layout.empty
    ? [
        ["Leaf (detected)", `${L(layout.page.width_px)} × ${L(layout.page.height_px)}`],
        ["Written space (h × w)", `${L(layout.written_space.height_px)} × ${L(layout.written_space.width_px)}`],
        ["Margins top / bottom", `${L(layout.margins_px.top)} / ${L(layout.margins_px.bottom)}`],
        ["Margins left / right", `${L(layout.margins_px.left)} / ${L(layout.margins_px.right)}`],
        ...(zones.length > 1
          ? [["Zones (top to bottom)", zones.map((z) => `${z.kind === "heading" ? "heading" : `${z.n_text_columns} col.`} × ${z.n_lines} l.`).join(" · ")]]
          : []),
        ["Text columns" + (zones.length > 1 ? " (largest zone)" : ""), String(layout.n_text_columns)],
        ["Columns incl. margin columns", String(layout.n_columns_total)],
        [
          "Column widths",
          layout.columns.map((c) => `${L(c.width_px)}${c.kind === "text" ? "" : " (narrow)"}`).join(", "),
        ],
        ["Lines per column", layout.columns.map((c) => c.n_lines).join(" / ")],
        ["Lines per page (ruled)", String(layout.lines_per_page)],
        ["Lines with writing", String(layout.lines_written)],
        ["Line spacing (ruling unit)", L(layout.line_pitch_px, 1)],
        ["x-height (approx.)", L(layout.x_height_px, 1)],
        ["Vertical lines", `${layout.vertical_rules.length} (${layout.ruling.vertical_visible} visible ruling, the rest from the script)`],
        ["Horizontal ruling", layout.ruling.horizontal_visible ? "visible" : "not visible"],
        ["Through-ruled lines", String(layout.ruling.through_lines)],
        ["Written above the top line", yesNo(layout.written_above_top_line)],
        ["Pricking", layout.pricking.detected ? `yes (${layout.pricking.points.length})` : "not found"],
        [
          "Marginal notes",
          layout.marginalia?.count
            ? `${layout.marginalia.count} (left ${layout.marginalia.left}, right ${layout.marginalia.right}) · lines: ${layout.marginalia.items.map((m) => m.n_lines).join(", ")}`
            : "none",
        ],
        ["Skew", `${layout.skew_deg}°`],
      ]
    : [];

  return (
    <Dialog.Root open={open} onOpenChange={(e) => !e.open && onClose()} size="cover" placement="center">
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <HStack justify="space-between" w="100%" pr={10} wrap="wrap" gap={3}>
                <Dialog.Title>Layout analysis{image ? ` — ${image.name}` : ""}</Dialog.Title>
                <HStack gap={2} wrap="wrap">
                  <Group attached>
                    {["px", "mm"].map((u) => (
                      <Button
                        key={u}
                        size="sm"
                        variant={effUnit === u ? "solid" : "outline"}
                        disabled={u === "mm" && !ppm}
                        title={u === "mm" && !ppm ? "Set the leaf size or use Photogrammetry first" : undefined}
                        onClick={() => setUnit(u)}
                      >
                        {u}
                      </Button>
                    ))}
                  </Group>
                  <Button size="sm" variant="outline" onClick={runAnalysis} loading={busy}>
                    Re-analyze
                  </Button>
                  <Button size="sm" variant="subtle" colorPalette="purple" onClick={onOpenPhotogrammetry}>
                    Photogrammetry…
                  </Button>
                </HStack>
              </HStack>
            </Dialog.Header>
            <Dialog.Body overflowY="auto">
              {busy && !layout ? (
                <Flex h="60vh" align="center" justify="center" gap={3}>
                  <Spinner /> <Text>Analysing the page layout…</Text>
                </Flex>
              ) : !layout ? (
                <Text>No analysis.</Text>
              ) : layout.empty ? (
                <Text color="orange.600">No text block found on this image. {layout.warnings?.join(" ")}</Text>
              ) : (
                <Flex gap={4} direction={{ base: "column", xl: "row" }} align="stretch">
                  <Stack flex="1" minW={0} gap={2}>
                    <HStack gap={3} wrap="wrap">
                      {LAYERS.map(([key, label, c]) => (
                        <Checkbox.Root
                          key={key}
                          size="sm"
                          checked={layers[key]}
                          onCheckedChange={(e) => setLayers((l) => ({ ...l, [key]: !!e.checked }))}
                        >
                          <Checkbox.HiddenInput />
                          <Checkbox.Control borderColor={c} />
                          <Checkbox.Label>
                            <Text as="span" color={c} fontWeight="semibold">{label}</Text>
                          </Checkbox.Label>
                        </Checkbox.Root>
                      ))}
                    </HStack>
                    <Box bg="gray.800" borderRadius="md" overflow="hidden">
                      <svg
                        ref={setSvgEl}
                        viewBox={`0 0 ${W} ${H}`}
                        preserveAspectRatio="xMidYMid meet"
                        style={{ width: "100%", height: "70vh", display: "block" }}
                      >
                        <image href={image.original} x="0" y="0" width={W} height={H} />
                        <Overlay layout={layout} layers={layers} k={k} />
                      </svg>
                    </Box>
                    <Text fontSize="xs" color="gray.500">
                      Solid red: visible ruling · dashed orange: line inferred from the script · thick dark red: line ruled
                      through the margins · dashed: ruled line without writing.
                    </Text>
                  </Stack>

                  <Stack w={{ base: "100%", xl: "560px" }} flexShrink={0} gap={4}>
                    <Stack gap={2} borderWidth="1px" borderRadius="md" p={3} bg="gray.50">
                      <HStack justify="space-between">
                        <Text fontWeight="bold">Physical size of the leaf</Text>
                        {ppm ? (
                          <Badge colorPalette="green">{fmtScale(ppm)} · {payload.scale_source === "project" ? "manuscript default" : "this image"}</Badge>
                        ) : (
                          <Badge colorPalette="orange">no scale - values in px</Badge>
                        )}
                      </HStack>
                      <HStack align="end" gap={2} wrap="wrap">
                        <Stack gap={0}>
                          <Text fontSize="xs" color="gray.600">Width</Text>
                          <Input size="sm" w="80px" bg="white" value={wMm} onChange={(e) => setWMm(e.target.value)} inputMode="decimal" />
                        </Stack>
                        <Text pb={1}>×</Text>
                        <Stack gap={0}>
                          <Text fontSize="xs" color="gray.600">Height</Text>
                          <Input size="sm" w="80px" bg="white" value={hMm} onChange={(e) => setHMm(e.target.value)} inputMode="decimal" />
                        </Stack>
                        <Text pb={1} fontSize="sm">mm</Text>
                        <Stack gap={0}>
                          <Text fontSize="xs" color="gray.600">Scale</Text>
                          <Input size="sm" w="100px" bg="gray.100" readOnly tabIndex={-1} value={manualPpm ? fmtScale(manualPpm) : ""} />
                        </Stack>
                        <Button size="sm" onClick={applyManualSize} disabled={!manualPpm} loading={savingSize}>
                          Apply
                        </Button>
                      </HStack>
                      <Text fontSize="xs" color="gray.500">
                        Typed sizes are matched to the detected leaf outline (yellow). For a precise scale use
                        Photogrammetry (adjustable edges, or a ruler in the photo).
                      </Text>
                    </Stack>

                    <Stack gap={2} borderWidth="1px" borderRadius="md" p={3}>
                      <HStack justify="space-between" wrap="wrap" gap={2}>
                        <HStack gap={2}>
                          <Text fontWeight="bold">Simplified layout</Text>
                          <Badge colorPalette={payload?.group ? "blue" : "gray"} title={payload?.group ? "Layout type from the manuscript analysis" : "Not grouped yet - analyse the whole manuscript to get the layout types"}>
                            {payload?.group ? `type ${payload.group}` : "not grouped"}
                          </Badge>
                        </HStack>
                        <Button size="xs" variant="outline" onClick={downloadSchematic} loading={downloading}>
                          Download {fileName}
                        </Button>
                      </HStack>
                      <Flex justify="center" bg="gray.100" borderRadius="md" p={3}>
                        <LayoutSchematic geometry={payload?.schematic} height={240} maxWidth={500} title={fileName} />
                      </Flex>
                      {payload?.outdated && (
                        <Text fontSize="xs" color="orange.600">
                          Analysed with an older version of the algorithm - Re-analyze for the current result.
                        </Text>
                      )}
                    </Stack>

                    <Stack gap={1}>
                      <HStack justify="space-between">
                        <Text fontWeight="bold">Layout</Text>
                        <Button size="xs" variant="outline" onClick={copyTsv}>Copy row (TSV)</Button>
                      </HStack>
                      <KV rows={CODICOLOGICAL_COLUMNS.filter(([key]) => key !== "name").map(([key, label]) => [label, row?.[key] || "–"])} />
                    </Stack>

                    <Stack gap={1}>
                      <Text fontWeight="bold">Measurements</Text>
                      <KV rows={measurements} />
                    </Stack>
                    {layout.warnings?.length > 0 && (
                      <Text fontSize="xs" color="orange.600">{layout.warnings.join(" ")}</Text>
                    )}
                    {payload?.analyzed_at && (
                      <Text fontSize="xs" color="gray.500">
                        Analysed {new Date(payload.analyzed_at + "Z").toLocaleString()} · algorithm v{layout.version} (no AI)
                      </Text>
                    )}
                  </Stack>
                </Flex>
              )}
            </Dialog.Body>
            <Dialog.CloseTrigger asChild>
              <CloseButton size="sm" />
            </Dialog.CloseTrigger>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );
};

LayoutAnalysisDialog.propTypes = {
  open: PropTypes.bool,
  onClose: PropTypes.func.isRequired,
  image: PropTypes.object,
  onOpenPhotogrammetry: PropTypes.func,
  refreshKey: PropTypes.number,
  onScaleSaved: PropTypes.func,
};

export default LayoutAnalysisDialog;
