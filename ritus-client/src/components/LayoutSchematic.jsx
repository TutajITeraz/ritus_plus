import PropTypes from "prop-types";

// The simplified layout diagram (as the hand-made Layout-*.png): the leaf in
// black, the ruled lines that frame the text in white, edge to edge. Drawn
// from layout_analysis.schematic_geometry (fractions of the leaf); the PNG
// the server sends for download is drawn from the same geometry.
const LayoutSchematic = ({ geometry, height = 260, maxWidth, title }) => {
  if (!geometry) return null;
  const H = 1000;
  const W = Math.max(10, Math.round(H * (geometry.aspect || 0.7)));
  const sw = H / 150;
  // fit into height x maxWidth (a landscape strip must not overflow)
  let h = height;
  let w = (height * W) / H;
  if (maxWidth && w > maxWidth) {
    w = maxWidth;
    h = (maxWidth * H) / W;
  }
  return (
    <svg
      viewBox={`0 0 ${W} ${H}`}
      style={{ height: h, width: w, display: "block" }}
      role="img"
      aria-label={title || "Layout diagram"}
    >
      {title && <title>{title}</title>}
      <rect x="0" y="0" width={W} height={H} fill="#000" />
      {geometry.h.map((v, i) => (
        <line key={`h${i}`} x1={0} x2={W} y1={v * H} y2={v * H} stroke="#fff" strokeWidth={sw} />
      ))}
      {geometry.v.map((s, i) => (
        <line key={`v${i}`} x1={s.u * W} x2={s.u * W} y1={s.v0 * H} y2={s.v1 * H} stroke="#fff" strokeWidth={sw} />
      ))}
    </svg>
  );
};

LayoutSchematic.propTypes = {
  geometry: PropTypes.shape({
    aspect: PropTypes.number,
    h: PropTypes.arrayOf(PropTypes.number),
    v: PropTypes.arrayOf(PropTypes.object),
  }),
  height: PropTypes.number,
  maxWidth: PropTypes.number,
  title: PropTypes.string,
};

export default LayoutSchematic;
