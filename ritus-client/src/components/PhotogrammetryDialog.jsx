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
} from "@chakra-ui/react";
import { useEffect, useMemo, useState, useCallback } from "react";
import PropTypes from "prop-types";
import { fetchPhotogrammetry, saveImageScale } from "../apiUtils";
import { toaster } from "@/components/ui/toaster";
import { segLength, fmtScale } from "../utils/layoutFormat";

// Segment colours: width = red, height = blue, ruler = pink.
const COLORS = { width: "#e53e3e", height: "#3182ce", ruler: "#d53f8c" };
const LABELS = { width: "width", height: "height", ruler: "ruler" };
const LOUPE = 170; // px on screen
const LOUPE_ZOOM = 4;

const parsePos = (s) => {
  const v = parseFloat(String(s ?? "").replace(",", "."));
  return Number.isFinite(v) && v > 0 ? v : null;
};

const defaultRuler = (w, h) => [
  [w * 0.08, h * 0.3],
  [w * 0.08, h * 0.6],
];

// A field the user types into is white; a value computed from the others is
// grey and read-only.
const Field = ({ label, value, onChange, computed, suffix, width = "110px" }) => (
  <Stack gap={0}>
    <Text fontSize="xs" color="gray.600">{label}</Text>
    <HStack gap={1}>
      <Input
        size="sm"
        w={width}
        value={value ?? ""}
        onChange={(e) => onChange?.(e.target.value)}
        readOnly={computed}
        bg={computed ? "gray.100" : "white"}
        color={computed ? "gray.700" : "black"}
        tabIndex={computed ? -1 : 0}
        inputMode="decimal"
      />
      {suffix && <Text fontSize="sm" color="gray.600">{suffix}</Text>}
    </HStack>
  </Stack>
);

Field.propTypes = {
  label: PropTypes.string,
  value: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
  onChange: PropTypes.func,
  computed: PropTypes.bool,
  suffix: PropTypes.string,
  width: PropTypes.string,
};

const PhotogrammetryDialog = ({ open, onClose, image, onSaved }) => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [segs, setSegs] = useState(null);
  const [useRuler, setUseRuler] = useState(false);
  const [widthMm, setWidthMm] = useState("");
  const [heightMm, setHeightMm] = useState("");
  const [rulerMm, setRulerMm] = useState("");
  const [applyToProject, setApplyToProject] = useState(true);
  const [drag, setDrag] = useState(null); // {key, idx}
  const [cursor, setCursor] = useState(null); // image coords, for the loupe
  const [k, setK] = useState(1); // image px per screen px
  const [svgEl, setSvgEl] = useState(null); // state, not a ref: it mounts after loading

  const W = data?.image_width || 1;
  const H = data?.image_height || 1;

  useEffect(() => {
    if (!open || !image) return;
    let cancelled = false;
    setLoading(true);
    setData(null);
    fetchPhotogrammetry(image.id)
      .then((d) => {
        if (cancelled) return;
        setData(d);
        const saved = d.saved || {};
        setSegs({
          width: saved.width || d.suggested.width,
          height: saved.height || d.suggested.height,
          ruler: saved.ruler || defaultRuler(d.image_width, d.image_height),
        });
        setUseRuler(!!saved.use_ruler);
        setRulerMm(saved.ruler_mm ? String(saved.ruler_mm) : "");
        const w = d.phys_width_mm ?? d.project_page_width_mm;
        const h = d.phys_height_mm ?? d.project_page_height_mm;
        setWidthMm(w ? String(+w.toFixed(1)) : "");
        setHeightMm(h ? String(+h.toFixed(1)) : "");
      })
      .catch((e) => toaster.create({ title: "Photogrammetry", description: e.message, type: "error" }))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [open, image]);

  // keep track of how many image px one screen px is (handle size, loupe)
  useEffect(() => {
    const svg = svgEl;
    if (!svg) return;
    const update = () => {
      const r = svg.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) setK(Math.max(W / r.width, H / r.height));
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(svg);
    return () => ro.disconnect();
  }, [W, H, svgEl]);

  const toImage = useCallback((evt) => {
    const svg = svgEl;
    const pt = svg.createSVGPoint();
    pt.x = evt.clientX;
    pt.y = evt.clientY;
    const p = pt.matrixTransform(svg.getScreenCTM().inverse());
    return [Math.min(W, Math.max(0, p.x)), Math.min(H, Math.max(0, p.y))];
  }, [W, H, svgEl]);

  const onPointerMove = (evt) => {
    if (!drag) return;
    const p = toImage(evt);
    setCursor(p);
    setSegs((s) => {
      const seg = s[drag.key].map((q) => [...q]);
      seg[drag.idx] = p;
      return { ...s, [drag.key]: seg };
    });
  };

  const endDrag = () => {
    setDrag(null);
    setCursor(null);
  };

  // --- the numbers ---------------------------------------------------------
  const Lw = segLength(segs?.width);
  const Lh = segLength(segs?.height);
  const Lr = segLength(segs?.ruler);

  const calc = useMemo(() => {
    if (useRuler) {
      const rm = parsePos(rulerMm);
      const ppm = rm && Lr > 0 ? Lr / rm : null;
      return { ppm, w: ppm ? Lw / ppm : null, h: ppm ? Lh / ppm : null, spread: null };
    }
    const w = parsePos(widthMm);
    const h = parsePos(heightMm);
    const pw = w ? Lw / w : null;
    const ph = h ? Lh / h : null;
    const vals = [pw, ph].filter(Boolean);
    const ppm = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
    const spread = pw && ph ? Math.abs(pw - ph) / ppm : null;
    return { ppm, w, h, spread };
  }, [useRuler, rulerMm, widthMm, heightMm, Lw, Lh, Lr]);

  const handleSave = async () => {
    if (!calc.ppm) {
      toaster.create({
        title: "Nothing to save",
        description: useRuler ? "Enter the length of the ruler segment." : "Enter the width and/or height of the leaf.",
        type: "warning",
      });
      return;
    }
    setSaving(true);
    try {
      const res = await saveImageScale(image.id, {
        phys_width_mm: calc.w,
        phys_height_mm: calc.h,
        px_per_mm: calc.ppm,
        scale_source: useRuler ? "ruler" : "page",
        segments: { ...segs, use_ruler: useRuler, ruler_mm: parsePos(rulerMm) },
        apply_to_project: applyToProject,
      });
      toaster.create({ title: "Scale saved", description: fmtScale(res.px_per_mm), type: "success", duration: 3000 });
      onSaved?.(res);
      onClose();
    } catch (e) {
      toaster.create({ title: "Save failed", description: e.message, type: "error" });
    } finally {
      setSaving(false);
    }
  };

  const resetEdges = () =>
    data && setSegs((s) => ({ ...s, width: data.suggested.width, height: data.suggested.height }));

  // --- drawing ----------------------------------------------------------------
  const shown = useRuler ? ["width", "height", "ruler"] : ["width", "height"];
  const r = 7 * k;
  const sw = 2.5 * k;

  const segmentLabel = (key) => {
    const L = segLength(segs[key]);
    const mm = calc.ppm ? ` · ${(L / calc.ppm).toFixed(1)} mm` : "";
    return `${LABELS[key]}: ${Math.round(L)} px${mm}`;
  };

  const loupeView = cursor
    ? (() => {
        const span = (LOUPE * k) / LOUPE_ZOOM;
        return `${cursor[0] - span / 2} ${cursor[1] - span / 2} ${span} ${span}`;
      })()
    : null;

  return (
    <Dialog.Root open={open} onOpenChange={(e) => !e.open && onClose()} size="cover" placement="center">
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <Dialog.Title>Photogrammetry{image ? ` — ${image.name}` : ""}</Dialog.Title>
            </Dialog.Header>
            <Dialog.Body overflowY="auto">
              {loading || !segs ? (
                <Flex h="60vh" align="center" justify="center" gap={3}>
                  <Spinner /> <Text>Finding the leaf edges…</Text>
                </Flex>
              ) : (
                <Flex gap={4} align="stretch" direction={{ base: "column", lg: "row" }}>
                  <Box position="relative" flex="1" minW={0} bg="gray.800" borderRadius="md" overflow="hidden">
                    <svg
                      ref={setSvgEl}
                      viewBox={`0 0 ${W} ${H}`}
                      preserveAspectRatio="xMidYMid meet"
                      style={{ width: "100%", height: "72vh", display: "block", touchAction: "none" }}
                      onPointerMove={onPointerMove}
                      onPointerUp={endDrag}
                      onPointerLeave={endDrag}
                    >
                      <image href={image.original} x="0" y="0" width={W} height={H} />
                      {shown.map((key) => {
                        const [a, b] = segs[key];
                        // label at a quarter of the segment, off to the side,
                        // so the crossing width / height labels never overlap
                        const q = [a[0] + (b[0] - a[0]) * 0.25, a[1] + (b[1] - a[1]) * 0.25];
                        const vertical = Math.abs(b[1] - a[1]) > Math.abs(b[0] - a[0]);
                        const lx = q[0] + (vertical ? 12 * k : 0);
                        const ly = q[1] + (vertical ? 0 : -12 * k);
                        return (
                          <g key={key}>
                            <line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="white" strokeWidth={sw * 2} opacity={0.5} />
                            <line x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke={COLORS[key]} strokeWidth={sw} />
                            <text
                              x={lx}
                              y={ly}
                              fontSize={16 * k}
                              fill={COLORS[key]}
                              stroke="white"
                              strokeWidth={3 * k}
                              paintOrder="stroke"
                              fontWeight="bold"
                            >
                              {segmentLabel(key)}
                            </text>
                            {[a, b].map((p, idx) => (
                              <circle
                                key={idx}
                                cx={p[0]}
                                cy={p[1]}
                                r={r}
                                fill={COLORS[key]}
                                stroke="white"
                                strokeWidth={2 * k}
                                style={{ cursor: "grab" }}
                                onPointerDown={(evt) => {
                                  evt.currentTarget.ownerSVGElement.setPointerCapture?.(evt.pointerId);
                                  setDrag({ key, idx });
                                  setCursor(p);
                                }}
                              />
                            ))}
                          </g>
                        );
                      })}
                    </svg>
                    {loupeView && (
                      <Box position="absolute" top="8px" right="8px" borderWidth="2px" borderColor="white" borderRadius="md" overflow="hidden" boxShadow="lg" pointerEvents="none">
                        <svg viewBox={loupeView} width={LOUPE} height={LOUPE} style={{ display: "block", background: "#222" }}>
                          <image href={image.original} x="0" y="0" width={W} height={H} />
                          {shown.map((key) => (
                            <line
                              key={key}
                              x1={segs[key][0][0]}
                              y1={segs[key][0][1]}
                              x2={segs[key][1][0]}
                              y2={segs[key][1][1]}
                              stroke={COLORS[key]}
                              strokeWidth={(sw / LOUPE_ZOOM) * 1.5}
                            />
                          ))}
                          <line x1={cursor[0]} y1={cursor[1] - 1e5} x2={cursor[0]} y2={cursor[1] + 1e5} stroke="yellow" strokeWidth={k / LOUPE_ZOOM} />
                          <line x1={cursor[0] - 1e5} y1={cursor[1]} x2={cursor[0] + 1e5} y2={cursor[1]} stroke="yellow" strokeWidth={k / LOUPE_ZOOM} />
                        </svg>
                      </Box>
                    )}
                  </Box>

                  <Stack w={{ base: "100%", lg: "300px" }} gap={4} flexShrink={0}>
                    <Text fontSize="sm" color="gray.600">
                      Drag the end points of the <b style={{ color: COLORS.width }}>red</b> (width) and{" "}
                      <b style={{ color: COLORS.height }}>blue</b> (height) segments onto the edges of the leaf.
                      White fields are typed in, grey ones are computed.
                    </Text>
                    <Button size="xs" variant="outline" onClick={resetEdges}>
                      Put segments back on the detected edges
                    </Button>

                    <Checkbox.Root checked={useRuler} onCheckedChange={(e) => setUseRuler(!!e.checked)}>
                      <Checkbox.HiddenInput />
                      <Checkbox.Control>
                        <Checkbox.Indicator />
                      </Checkbox.Control>
                      <Checkbox.Label>Use a ruler (scale bar) in the photo</Checkbox.Label>
                    </Checkbox.Root>

                    {useRuler && (
                      <Stack gap={1}>
                        <Text fontSize="xs" color="gray.600">
                          Put the <b style={{ color: COLORS.ruler }}>pink</b> segment along the ruler and type the length it covers.
                        </Text>
                        <Field label="Ruler segment length" value={rulerMm} onChange={setRulerMm} suffix="mm" />
                      </Stack>
                    )}

                    <HStack align="end" gap={3}>
                      <Field
                        label="Leaf width"
                        value={useRuler ? (calc.w ? calc.w.toFixed(1) : "") : widthMm}
                        onChange={setWidthMm}
                        computed={useRuler}
                        suffix="mm"
                        width="90px"
                      />
                      <Field
                        label="Leaf height"
                        value={useRuler ? (calc.h ? calc.h.toFixed(1) : "") : heightMm}
                        onChange={setHeightMm}
                        computed={useRuler}
                        suffix="mm"
                        width="90px"
                      />
                    </HStack>
                    <HStack align="end" gap={3}>
                      <Field label="Scale" value={calc.ppm ? (calc.ppm * 10).toFixed(2) : ""} computed suffix="px/cm" width="90px" />
                      <Field label="Scale" value={calc.ppm ? calc.ppm.toFixed(3) : ""} computed suffix="px/mm" width="90px" />
                    </HStack>
                    {calc.spread != null && (
                      <Text fontSize="xs" color={calc.spread > 0.03 ? "orange.600" : "green.600"}>
                        Width and height give scales {(calc.spread * 100).toFixed(1)}% apart
                        {calc.spread > 0.03
                          ? " — the photo is probably taken at an angle, or a segment is off the edge."
                          : " — consistent."}
                      </Text>
                    )}
                    <Checkbox.Root checked={applyToProject} onCheckedChange={(e) => setApplyToProject(!!e.checked)}>
                      <Checkbox.HiddenInput />
                      <Checkbox.Control>
                        <Checkbox.Indicator />
                      </Checkbox.Control>
                      <Checkbox.Label>Use as the manuscript&apos;s leaf size and scale (all pages)</Checkbox.Label>
                    </Checkbox.Root>
                  </Stack>
                </Flex>
              )}
            </Dialog.Body>
            <Dialog.Footer>
              <Button variant="outline" onClick={onClose}>Cancel</Button>
              <Button colorPalette="purple" loading={saving} disabled={!calc.ppm} onClick={handleSave}>
                Save scale
              </Button>
            </Dialog.Footer>
            <Dialog.CloseTrigger asChild>
              <CloseButton size="sm" />
            </Dialog.CloseTrigger>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );
};

PhotogrammetryDialog.propTypes = {
  open: PropTypes.bool,
  onClose: PropTypes.func.isRequired,
  image: PropTypes.object,
  onSaved: PropTypes.func,
};

export default PhotogrammetryDialog;
