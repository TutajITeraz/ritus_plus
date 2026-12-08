"""Codicological page-layout analysis without AI.

Given a photograph / scan of one manuscript page, measure what a
codicologist records in a "layout" description:

* the leaf (page) outline and the margins around the written space,
* the written space (height x width),
* the number of text columns, plus narrow "margin" columns (initial
  columns, calendar number columns, ...),
* the number of written lines per column / per page and the line pitch,
* the ruling: vertical and horizontal ruled lines that can be seen, which
  horizontals run through to the page edge, the distances between them,
  how it was ruled (ink / plummet / not visible),
* whether the text is written above or below the top ruled line,
* pricking holes in the outer margin.

Everything is classical image processing (OpenCV / NumPy / SciPy), so it is
fast, deterministic and needs neither kraken nor a language model.

The central idea is the *line grid*: a manuscript is ruled at a constant
pitch, so the ink profile of a text block is periodic. The pitch and phase of
that period are found by autocorrelation, every written line is snapped to
the grid, and empty grid rows (calendar pages!) still count as lines between
the first and the last written one. Columns are the x-ranges that the grid
rows actually write into. Visible ruling - long thin straight lines,
morphologically separated from the script - refines the edges when it is
there; on pages ruled in dry point it simply is not, and the result then
falls back to edges inferred from the script itself.

All positions in the result are in pixels of the *original* image. When the
physical scale is known (``px_per_mm``) every length is also given in mm.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter

logger = logging.getLogger(__name__)

# Images are analysed at (at most) this long side. Manuscript ruling and
# script survive this comfortably; it keeps a full IIIF page under a second.
WORK_LONG_SIDE = 1800

ALGORITHM_VERSION = "1.2"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _odd(n):
    n = int(round(n))
    return max(3, n | 1)


def _runs(mask_1d):
    """[(start, end_exclusive), ...] of True runs in a 1-D boolean array."""
    m = np.concatenate([[False], np.asarray(mask_1d, bool), [False]])
    d = np.diff(m.astype(np.int8))
    starts = np.where(d == 1)[0]
    ends = np.where(d == -1)[0]
    return list(zip(starts.tolist(), ends.tolist()))


def _robust_z(p):
    """Robust z-score of a 1-D profile against its own median/MAD."""
    med = np.median(p)
    mad = np.median(np.abs(p - med)) * 1.4826 + 1e-6
    return (p - med) / mad


def _local_z(p, win):
    """z-score against a running median / MAD (handles slow trends)."""
    win = _odd(win)
    med = median_filter(p, size=win, mode="nearest")
    dev = np.abs(p - med)
    mad = median_filter(dev, size=win, mode="nearest") * 1.4826 + 1e-6
    return (p - med) / mad


def _peaks(z, thr, min_dist):
    """Local maxima of z above thr, at least min_dist apart (greedy NMS)."""
    cand = np.where((z > thr) & (z >= np.roll(z, 1)) & (z >= np.roll(z, -1)))[0]
    cand = sorted(cand.tolist(), key=lambda i: -z[i])
    taken = []
    for c in cand:
        if all(abs(c - t) >= min_dist for t in taken):
            taken.append(c)
    return sorted(taken)


def load_image(image):
    """Accept a path, a PIL image or an ndarray; return a BGR uint8 array."""
    if isinstance(image, np.ndarray):
        arr = image
        if arr.ndim == 2:
            return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
        if arr.shape[2] == 4:
            return cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
        return arr
    if isinstance(image, str):
        arr = cv2.imread(image, cv2.IMREAD_COLOR)
        if arr is not None:
            return arr
    from PIL import Image as PILImage  # TIFF variants cv2 cannot read
    pil = image if not isinstance(image, str) else PILImage.open(image)
    pil = pil.convert("RGB")
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------------------
# data holders
# ---------------------------------------------------------------------------

@dataclass
class _Work:
    """Everything derived from the working-resolution image."""
    bgr: np.ndarray
    L: np.ndarray
    A: np.ndarray
    B: np.ndarray
    scale: float                      # work px / original px
    rot: np.ndarray = None            # 2x3 affine: original-work -> deskewed
    rot_inv: np.ndarray = None
    skew_deg: float = 0.0
    page_mask: np.ndarray = None
    ink: np.ndarray = None            # script (ruling removed)
    ink_red: np.ndarray = None
    hlines: np.ndarray = None         # visible horizontal ruling (ink)
    vlines: np.ndarray = None
    char_h: float = 0.0
    diff: np.ndarray = None           # background L minus L (darkness)
    ink_all: np.ndarray = None        # every non-ruling ink, decoration too
    warnings: list = field(default_factory=list)


# ---------------------------------------------------------------------------
# 1. page / leaf
# ---------------------------------------------------------------------------

def _coarse_page_mask(L):
    h, w = L.shape
    long_side = max(h, w)
    blur = cv2.GaussianBlur(L, (0, 0), max(2.0, long_side / 300))
    _, m = cv2.threshold(blur.astype(np.uint8), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(long_side / 80),) * 2)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
    n, lbl, st, _ = cv2.connectedComponentsWithStats(m)
    if n <= 1:
        return np.ones_like(L, dtype=bool)
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    m = (lbl == i).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(long_side / 25),) * 2)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
    # fill holes (text, stains)
    ff = m.copy()
    cv2.floodFill(ff, np.zeros((h + 2, w + 2), np.uint8), (0, 0), 255)
    m = m | cv2.bitwise_not(ff)
    return m > 0


# ---------------------------------------------------------------------------
# 2. ink
# ---------------------------------------------------------------------------

def _ink_masks(wk: _Work):
    L, A, B = wk.L, wk.A, wk.B
    h, w = L.shape
    long_side = max(h, w)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(long_side / 70),) * 2)
    L8 = np.clip(L, 0, 255).astype(np.uint8)
    bgL = cv2.morphologyEx(L8, cv2.MORPH_CLOSE, k)
    bgL = cv2.medianBlur(bgL, _odd(long_side / 70)).astype(np.float32)
    diff = bgL - L

    page = wk.page_mask
    er = cv2.erode(page.astype(np.uint8), np.ones((_odd(long_side / 150),) * 2, np.uint8)) > 0
    vals = diff[er]
    if vals.size > 1000:
        t, _ = cv2.threshold(np.clip(vals, 0, 255).astype(np.uint8).reshape(-1, 1), 0, 255,
                             cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        thr = float(np.clip(t, 18, 55))
    else:
        thr = 25.0
    dark = diff > thr

    bgA = cv2.medianBlur(np.clip(A, 0, 255).astype(np.uint8), _odd(long_side / 50)).astype(np.float32)
    bgB = cv2.medianBlur(np.clip(B, 0, 255).astype(np.uint8), _odd(long_side / 50)).astype(np.float32)
    red = ((A - bgA) > 11) & (diff > 6)
    blue = ((bgB - B) > 16) & (diff > 6)
    ink = (dark | red | blue) & er
    return ink, red & er, diff, thr


def _split_ruling(ink, long_side):
    """Separate long straight lines (visible ruling) from the script."""
    ink8 = ink.astype(np.uint8)
    ln = _odd(long_side / 14)
    # tolerate ~0.5 deg of residual skew by thickening across the line first
    hl = cv2.morphologyEx(cv2.dilate(ink8, np.ones((3, 1), np.uint8)), cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (ln, 1)))
    vl = cv2.morphologyEx(cv2.dilate(ink8, np.ones((1, 3), np.uint8)), cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (1, ln)))
    hl = (hl > 0) & ink
    vl = (vl > 0) & ink
    lines = cv2.dilate((hl | vl).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    script = ink & ~lines
    return script, hl, vl


def _clean_script(script):
    n, lbl, st, _ = cv2.connectedComponentsWithStats(script.astype(np.uint8), connectivity=8)
    if n <= 1:
        return script, 10.0
    area = st[:, cv2.CC_STAT_AREA]
    hgt = st[:, cv2.CC_STAT_HEIGHT]
    wid = st[:, cv2.CC_STAT_WIDTH]
    keep = area >= 6
    keep[0] = False
    sel = keep & (area >= 15) & (hgt >= 4) & (wid <= 6 * hgt)
    char_h = float(np.median(hgt[sel])) if sel.sum() > 20 else 12.0
    # drop specks far smaller than a letter, and huge blobs (stains, page shadow)
    keep &= area >= max(6, 0.04 * char_h * char_h)
    big = (hgt > 12 * char_h) | (wid > 40 * char_h)
    keep &= ~big
    return keep[lbl], char_h


# ---------------------------------------------------------------------------
# 3. deskew
# ---------------------------------------------------------------------------

def _estimate_skew(script):
    ys, xs = np.nonzero(script)
    if len(ys) < 500:
        return 0.0
    if len(ys) > 200000:
        idx = np.random.default_rng(0).choice(len(ys), 200000, replace=False)
        ys, xs = ys[idx], xs[idx]
    xs = xs - xs.mean()
    best, best_a = -1, 0.0
    for a in np.arange(-3.0, 3.01, 0.1):
        yy = ys - xs * math.tan(math.radians(a))
        hist = np.bincount(np.clip((yy - yy.min()).astype(int), 0, None))
        score = float((hist.astype(np.float64) ** 2).sum())
        if score > best:
            best, best_a = score, a
    return float(best_a)


# ---------------------------------------------------------------------------
# 4. line grid
# ---------------------------------------------------------------------------

def _line_pitch(profile, char_h):
    """Dominant period of a row profile (autocorrelation), in px."""
    p = profile - profile.mean()
    n = len(p)
    if n < 8 or not np.any(p):
        return None
    ac = np.correlate(p, p, mode="full")[n - 1:]
    ac = ac / (ac[0] + 1e-9)
    lo = max(3, int(0.9 * char_h))
    hi = min(n - 2, int(7 * char_h))
    if hi <= lo + 2:
        return None
    seg = ac[lo:hi]
    peaks = [i for i in range(1, len(seg) - 1) if seg[i] >= seg[i - 1] and seg[i] >= seg[i + 1] and seg[i] > 0.05]
    if not peaks:
        return None
    top = max(seg[i] for i in peaks)
    # smallest lag with a strong peak: avoids locking onto 2x / 3x the pitch
    for i in peaks:
        if seg[i] >= 0.6 * top:
            j = i
            break
    # parabolic refinement
    y0, y1, y2 = seg[j - 1], seg[j], seg[j + 1]
    den = y0 - 2 * y1 + y2
    off = 0.5 * (y0 - y2) / den if abs(den) > 1e-9 else 0.0
    return lo + j + off


def _fit_grid(profile, pitch, y_offset=0):
    """Snap the profile's line peaks to y = y0 + k*pitch.

    Returns (rows, pitch, y0) where rows is a list of dicts
    {k, y, mass} for every grid row from the first to the last written one.
    """
    n = len(profile)
    sm = gaussian_filter1d(profile.astype(np.float64), max(1.0, pitch / 8))
    pos = np.arange(n)

    def comb(p, ph):
        idx = np.arange(ph, n, p)
        return np.interp(idx, pos, sm).sum()

    # joint search over pitch (+-4 %) and phase: the autocorrelation pitch is
    # only good to a pixel or so, and over 30+ lines that error accumulates
    best, best_p, best_ph = -1.0, pitch, 0.0
    for p in np.linspace(0.96 * pitch, 1.04 * pitch, 33):
        for ph in np.arange(0, p, 0.5):
            s = comb(p, ph)
            if s > best:
                best, best_p, best_ph = s, p, ph
    pitch = float(best_p)
    ks = np.arange(0, int((n - 1 - best_ph) / pitch) + 1)
    ys = best_ph + ks * pitch
    # a row may sit a little off the ideal grid (cockled parchment, a photo
    # taken at an angle) - but only a little
    ref = []
    win = max(1, int(round(pitch * 0.15)))
    for y in ys:
        a, b = max(0, int(round(y)) - win), min(n, int(round(y)) + win + 1)
        if b - a < 3:
            ref.append(float(y))
            continue
        j = a + int(np.argmax(sm[a:b]))
        ref.append(float(j) if sm[j] > 1.15 * np.interp(y, pos, sm) else float(y))
    ref = np.array(ref, dtype=np.float64)
    mass = np.interp(ref, pos, sm)
    rows = [{"k": int(k), "y": float(y) + y_offset, "mass": float(m)} for k, y, m in zip(ks, ref, mass)]
    return rows, pitch, float(best_ph) + y_offset


# ---------------------------------------------------------------------------
# main entry point
# ---------------------------------------------------------------------------

def analyze_layout(image, px_per_mm=None, name=None):
    """Analyse one page image. See module docstring for what is measured.

    ``image``: path / PIL image / BGR ndarray.
    ``px_per_mm``: physical scale of the *original* image, if known.
    Returns a JSON-serialisable dict.
    """
    orig = load_image(image)
    oh, ow = orig.shape[:2]
    wk, res = _analyze_image(orig)
    out = _finalize(res, wk, ow, oh, px_per_mm, name)
    return _jsonable(out)


def _analyze_image(orig):
    """Working-resolution, deskewed analysis -> (_Work, raw result)."""
    oh, ow = orig.shape[:2]
    scale = min(1.0, WORK_LONG_SIDE / max(oh, ow))
    work = cv2.resize(orig, (int(round(ow * scale)), int(round(oh * scale))), interpolation=cv2.INTER_AREA) if scale < 1 else orig.copy()
    lab = cv2.cvtColor(work, cv2.COLOR_BGR2LAB).astype(np.float32)
    wk = _Work(bgr=work, L=lab[:, :, 0], A=lab[:, :, 1], B=lab[:, :, 2], scale=scale)
    h, w = wk.L.shape
    long_side = max(h, w)

    # --- page, ink, skew -------------------------------------------------
    wk.page_mask = _coarse_page_mask(wk.L)
    ink, red, diff, _ = _ink_masks(wk)
    script, _, _ = _split_ruling(ink, long_side)
    script, char_h = _clean_script(script)
    skew = _estimate_skew(script)
    if abs(skew) < 0.1:
        skew = 0.0
    wk.skew_deg = skew
    M = cv2.getRotationMatrix2D((w / 2, h / 2), skew, 1.0)
    wk.rot = M
    wk.rot_inv = cv2.invertAffineTransform(M)
    if skew != 0.0:
        def rot(a, interp=cv2.INTER_LINEAR, border=0):
            return cv2.warpAffine(a, M, (w, h), flags=interp, borderMode=cv2.BORDER_CONSTANT, borderValue=border)
        wk.bgr = rot(wk.bgr)
        lab = cv2.cvtColor(wk.bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        wk.L, wk.A, wk.B = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]
        wk.page_mask = rot(wk.page_mask.astype(np.uint8), cv2.INTER_NEAREST) > 0
        ink, red, diff, _ = _ink_masks(wk)
    wk.ink_red = red
    wk.diff = diff
    script, hl, vl = _split_ruling(ink, long_side)
    wk.ink_all = script
    script, char_h = _clean_script(script)
    wk.ink, wk.hlines, wk.vlines, wk.char_h = script, hl, vl, char_h

    return wk, _analyze_deskewed(wk)


def schematic_geometry(result):
    """The simplified layout diagram (as in tests/layout_tests/Layout-*.png):
    the leaf with the ruled lines that frame the text, every line drawn from
    edge to edge - horizontals across the whole leaf (top and bottom of the
    written space, lines ruled through the margins, boundaries between
    zones), verticals across the height of their zone.

    Coordinates are fractions of the leaf (u across, v down), so the diagram
    has the leaf's proportions. Returns None for an empty analysis."""
    if not result or result.get("empty") or "page" not in result:
        return None
    tl, tr, br, bl = [np.asarray(p, float) for p in result["page"]["polygon"]]
    ux, uy = tr - tl, bl - tl
    nx, ny = float(ux @ ux) or 1.0, float(uy @ uy) or 1.0

    def uv(p):
        d = np.asarray(p, float) - tl
        return float(d @ ux) / nx, float(d @ uy) / ny

    clip = lambda t: round(min(1.0, max(0.0, t)), 4)  # noqa: E731
    ws = result["written_space"]["polygon"]
    hs = [uv(ws[0])[1], uv(ws[3])[1]]
    for ln in result.get("lines", []):
        if ln.get("through"):
            hs.append(uv(ln["points"][0])[1])
    zones = result.get("zones") or [{"vertical_rules": result.get("vertical_rules", []),
                                     "polygon": ws}]
    bounds = []
    for a, b in zip(zones, zones[1:]):
        y = (uv(a["polygon"][3])[1] + uv(b["polygon"][0])[1]) / 2
        bounds.append(y)
        hs.append(y)
    verts = []
    for i, z in enumerate(zones):
        v0 = 0.0 if i == 0 else bounds[i - 1]
        v1 = 1.0 if i == len(zones) - 1 else bounds[i]
        for vr in z.get("vertical_rules", []):
            u = (uv(vr["points"][0])[0] + uv(vr["points"][1])[0]) / 2
            verts.append({"u": clip(u), "v0": clip(v0), "v1": clip(v1)})
    hs = sorted({clip(v) for v in hs})
    merged = []
    for v in hs:   # lines closer than ~0.4 % of the height are one line
        if not merged or v - merged[-1] > 0.004:
            merged.append(v)
    w, h = result["page"]["width_px"], result["page"]["height_px"]
    return {"aspect": round(w / h, 4) if h else 0.7, "h": merged, "v": verts}


def render_schematic_png(result, height=600):
    """PNG bytes of schematic_geometry: white lines on the black leaf."""
    g = schematic_geometry(result)
    if g is None:
        return None
    H = int(height)
    W = max(10, int(round(H * g["aspect"])))
    img = np.zeros((H, W), np.uint8)
    t = max(2, int(round(H / 150)))
    for v in g["h"]:
        y = int(round(v * (H - 1)))
        cv2.line(img, (0, y), (W - 1, y), 255, t)
    for s in g["v"]:
        x = int(round(s["u"] * (W - 1)))
        cv2.line(img, (x, int(round(s["v0"] * (H - 1)))), (x, int(round(s["v1"] * (H - 1)))), 255, t)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes() if ok else None


def mm_block(result, px_per_mm):
    """The lengths of an analysis in mm for a given scale (or None). Kept
    out of the stored analysis on purpose: the scale may be measured (or
    corrected) later, and every reader converts with the scale it has now."""
    if not px_per_mm or not result or result.get("empty") or "page" not in result:
        return None
    return _to_mm(result, px_per_mm)


def page_segments(result):
    """Measuring segments along the leaf edges for the photogrammetry dialog:
    'width' joins the middles of the left and right edges, 'height' the
    middles of the top and bottom edges (original-image px)."""
    if result.get("empty") or "page" not in result:
        w, h = result["image"]["width"], result["image"]["height"]
        poly = [[0.05 * w, 0.05 * h], [0.95 * w, 0.05 * h], [0.95 * w, 0.95 * h], [0.05 * w, 0.95 * h]]
    else:
        poly = result["page"]["polygon"]
    tl, tr, br, bl = poly
    mid = lambda a, b: [round((a[0] + b[0]) / 2, 1), round((a[1] + b[1]) / 2, 1)]  # noqa: E731
    return {"width": [mid(tl, bl), mid(tr, br)], "height": [mid(tl, tr), mid(bl, br)], "polygon": poly}


# ---------------------------------------------------------------------------
# analysis on the deskewed working image
# ---------------------------------------------------------------------------

def _row_bands(script, pitch, char_h, x0, x1):
    prof = script[:, x0:x1].sum(axis=1).astype(np.float64)
    rows, pitch, y0 = _fit_grid(prof, pitch)
    return rows, pitch, prof


def _segments_from_rows(script, rows, pitch, char_h, x0, x1, smear):
    """Column segments: x-ranges that the written grid rows write into."""
    h, w = script.shape
    half = max(2, int(pitch * 0.35))
    cov = np.zeros(x1 - x0, np.float64)
    bands = []
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, int(smear)), 1))
    for r in rows:
        y = int(r["y"])
        a, b = max(0, y - half), min(h, y + half + 1)
        band = script[a:b, x0:x1].any(axis=0).astype(np.uint8)
        band = cv2.dilate(band.reshape(1, -1), k).ravel() > 0
        bands.append(band)
        cov += band
    nrows = max(1, len(rows))
    cov /= nrows
    return cov, bands


def _char_like(script, char_h):
    """Keep components shaped like script (drops book-edge streaks, stains)."""
    n, lbl, st, _ = cv2.connectedComponentsWithStats(script.astype(np.uint8), connectivity=8)
    if n <= 1:
        return script
    hgt = st[:, cv2.CC_STAT_HEIGHT]
    wid = st[:, cv2.CC_STAT_WIDTH]
    area = st[:, cv2.CC_STAT_AREA]
    keep = (hgt <= 3.0 * char_h) & (wid <= 25 * char_h)
    # long thin vertical slivers (edges of the book block, cracks)
    keep &= ~((hgt > 1.8 * char_h) & (wid < 0.22 * hgt) & (area < 0.5 * hgt * np.maximum(1, wid)))
    keep[0] = False
    return keep[lbl]


def _written_rows(rows, frac=0.2):
    if not rows:
        return []
    mass = np.array([r["mass"] for r in rows])
    ref = np.percentile(mass, 90)
    return [r for r in rows if r["mass"] > frac * ref]


def _seed_core(text, rows_w, pitch, char_h, x0, x1):
    """x-range of the densest text area (used to seed the leaf search)."""
    h = text.shape[0]
    half = max(2, int(pitch * 0.35))
    cov = np.zeros(x1 - x0)
    for r in rows_w:
        y = int(r["y"])
        cov += text[max(0, y - half):min(h, y + half + 1), x0:x1].any(axis=0)
    cov = gaussian_filter1d(cov / max(1, len(rows_w)), max(1, char_h))
    if cov.max() <= 0:
        return x0, x1
    best = max(_runs(cov > 0.3 * cov.max()), key=lambda ab: cov[ab[0]:ab[1]].sum())
    return best[0] + x0, best[1] + x0


def _find_leaf(wk, core_box):
    """Grow the leaf outline outwards from the text core.

    A pixel is "leaf" when its colour is close to the parchment around the
    script and it is not strongly textured. The scan stops at the dark
    background, at the striped edges of the book block, at the gutter shadow
    or at a neighbouring page - whichever comes first.
    """
    L, A, B = wk.L, wk.A, wk.B
    h, w = L.shape
    char_h = wk.char_h
    cx0, cy0, cx1, cy1 = core_box
    inkd = cv2.dilate(wk.ink.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    sample = np.zeros_like(inkd)
    sample[cy0:cy1, cx0:cx1] = True
    sample &= ~inkd & ~wk.hlines & ~wk.vlines
    if sample.sum() < 200:
        sample = ~inkd
    chans = []
    for C, floor in ((L, 7.0), (A, 3.0), (B, 4.5)):
        v = C[sample]
        med = float(np.median(v))
        sd = max(floor, float(np.median(np.abs(v - med))) * 1.4826)
        chans.append(((C - med) / sd) ** 2)
    dist = np.sqrt(chans[0] + chans[1] + chans[2])
    Lb = cv2.GaussianBlur(L, (0, 0), 1.0)
    gx = np.abs(cv2.Sobel(Lb, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(Lb, cv2.CV_32F, 0, 1, ksize=3))
    k = _odd(max(5, char_h * 0.8))
    # script is written on the leaf: letter-shaped ink anywhere counts
    # (the edges of a book block are streaks, not letters) - and the edges of
    # the letters themselves are no "texture" of the background
    letters = cv2.dilate(_char_like(wk.ink, char_h).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    tex = cv2.blur(np.where(letters, 0, gx).astype(np.float32), (k, k))
    tex_ref = float(np.percentile(tex[sample], 90))
    # The edges of the book block (and of a neighbouring page's quire) are
    # parchment-coloured too, but they are a dense stack of parallel lines:
    # all their texture runs one way. Parchment is (nearly) isotropic.
    kw = (_odd(max(5, 0.5 * char_h)), _odd(max(9, 1.5 * char_h)))
    bx = cv2.blur(gx, kw)
    by = cv2.blur(gy, (kw[1], kw[0]))
    aniso_v = bx / (bx + cv2.blur(gy, kw) + 4.0)
    aniso_h = by / (by + cv2.blur(gx, (kw[1], kw[0])) + 4.0)
    bx_ref = float(np.percentile(bx[sample], 90)) + 1.0
    by_ref = float(np.percentile(by[sample], 90)) + 1.0
    stripes = ((aniso_v > 0.62) & (bx > 1.3 * bx_ref)) | ((aniso_h > 0.62) & (by > 1.3 * by_ref))
    leaf = (dist < 4.0) & (tex < 2.2 * tex_ref + 1) & ~stripes
    leaf |= inkd & sample.any()  # script inside the leaf is leaf too
    # script only counts inside the core
    core = np.zeros_like(leaf)
    core[cy0:cy1, cx0:cx1] = True
    leaf = (leaf & ~inkd) | (inkd & core) | ((dist < 4.0) & inkd & ~core & ~wk.vlines)
    # ruled lines and frames are drawn on the leaf - never a reason to stop
    # (horizontal ones only: vertical streaks are also what the edges of a
    # book block look like, and those must keep stopping the scan)
    rl = cv2.dilate(wk.hlines.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    leaf |= rl & (dist < 8.0)
    leaf_rows = leaf | (letters & ~stripes)

    stop = max(3, int(0.6 * char_h))

    def scan(frac_profile, start, step, limit):
        x = start
        bad = 0
        last_good = start
        while 0 <= x < limit if step > 0 else x >= 0:
            if frac_profile[x] < 0.5:
                bad += 1
                if bad >= stop:
                    return last_good
            else:
                bad = 0
                last_good = x
            x += step
            if step > 0 and x >= limit:
                break
        return last_good

    colf = gaussian_filter1d(leaf_rows[cy0:cy1, :].mean(axis=0), 1.0)
    rowf = gaussian_filter1d(leaf_rows[:, cx0:cx1].mean(axis=1), 1.0)
    lx0 = scan(colf, cx0, -1, w)
    lx1 = scan(colf, cx1 - 1, +1, w) + 1
    ly0 = scan(rowf, cy0, -1, h)
    ly1 = scan(rowf, cy1 - 1, +1, h) + 1
    return (int(lx0), int(ly0), int(lx1), int(ly1)), leaf


def _row_runs(text, rows, pitch, char_h, x0, x1, band=0.33):
    """Per written row: the x-runs of script (word groups)."""
    h = text.shape[0]
    half = max(2, int(pitch * band))
    s = max(1, int(round(0.45 * char_h)))
    k = np.ones((1, s), np.uint8)
    out = []
    for r in rows:
        y = int(r["y"])
        band = text[max(0, y - half):min(h, y + half + 1), x0:x1].any(axis=0).astype(np.uint8)
        sm = cv2.dilate(band.reshape(1, -1), k).ravel() > 0
        runs = []
        for a, b in _runs(sm):
            a2, b2 = a + s // 2, b - (s - s // 2)
            if b2 - a2 >= max(2, 0.3 * char_h):
                runs.append((a2 + x0, b2 + x0))
        out.append(runs)
    return out


def _aligned_edges(row_runs, which, char_h, min_support):
    """x positions where many rows start (or end) a run."""
    xs, rid = [], []
    for i, runs in enumerate(row_runs):
        for a, b in runs:
            xs.append(a if which == "start" else b)
            rid.append(i)
    if not xs:
        return []
    xs = np.array(xs)
    rid = np.array(rid)
    lo, hi = xs.min() - 5, xs.max() + 6
    hist = np.bincount(xs - lo, minlength=hi - lo).astype(np.float64)
    tol = max(2.0, 0.35 * char_h)
    sm = gaussian_filter1d(hist, max(1.0, tol / 2))
    cands = _peaks(sm, 0.0, max(3, int(0.8 * char_h)))
    found = []
    for c in cands:
        x = c + lo
        sel = np.abs(xs - x) <= tol
        support = len(set(rid[sel].tolist()))
        if support >= min_support:
            # refine: median of the contributing edges
            found.append({"x": float(np.median(xs[sel])), "support": support})
    return found


def _crossings(row_runs, x, char_h):
    m = 0.5 * char_h
    return sum(1 for runs in row_runs if any(a < x - m and b > x + m for a, b in runs))


def _analyze_deskewed(wk: _Work):
    script, char_h = wk.ink, wk.char_h
    h, w = script.shape
    page = wk.page_mask
    ys, xs = np.nonzero(page)
    px0, px1, py0, py1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    text = _char_like(script, char_h)

    # ---- global pitch + seed core ------------------------------------------
    prof = text[:, px0:px1].sum(axis=1).astype(np.float64)
    pitch = _line_pitch(gaussian_filter1d(prof, max(1, char_h / 4)), char_h)
    if pitch is None:
        wk.warnings.append("No regular text lines found.")
        return {"empty": True, "page_box": (px0, py0, px1, py1)}
    rows, pitch, _ = _fit_grid(prof, pitch)
    rows_w = _written_rows(rows)
    cx0, cx1 = _seed_core(text, rows_w, pitch, char_h, px0, px1)
    cprof = text[:, cx0:cx1].sum(axis=1).astype(np.float64)
    # the heaviest contiguous group of rows - not first/last written row,
    # or a textured background (carpet, cloth) below the book drags the core
    # off the leaf
    _, crows = _main_row_run(_fit_grid(cprof, pitch)[0], pitch)
    cy0 = int(crows[0]["y"] - pitch / 2) if crows else py0
    cy1 = int(crows[-1]["y"] + pitch / 2) if crows else py1

    # ---- leaf ---------------------------------------------------------------
    leaf_box, leaf_mask = _find_leaf(wk, (cx0, max(0, cy0), cx1, min(h, cy1)))
    lx0, ly0, lx1, ly1 = leaf_box
    inset = max(2, int(0.25 * char_h))
    inleaf = np.zeros_like(text)
    inleaf[ly0 + inset:ly1 - inset, lx0 + inset:lx1 - inset] = True
    text &= inleaf

    # ---- grid inside the leaf ----------------------------------------------
    lprof = text[:, lx0:lx1].sum(axis=1).astype(np.float64)
    p2 = _line_pitch(gaussian_filter1d(lprof, max(1, char_h / 4)), char_h)
    if p2 is not None and 0.7 * pitch < p2 < 1.4 * pitch:
        pitch = p2
    rows, pitch, gy0 = _fit_grid(lprof, pitch)
    rows_w = _written_rows(rows)

    if not rows_w:
        wk.warnings.append("No written lines found on the leaf.")
        return {"empty": True, "page_box": (px0, py0, px1, py1), "leaf": leaf_box}

    # ---- pass 1: columns over the whole leaf -> text block x-range -----------
    rr = _row_runs(text, rows_w, pitch, char_h, lx0, lx1)
    cols = _columns_from_runs(rr, lx0, lx1, char_h)
    _column_char_heights(text, cols, rows_w, pitch)
    block = _select_block(cols, char_h)
    if not block:
        wk.warnings.append("No text block found.")
        return {"empty": True, "page_box": (px0, py0, px1, py1), "leaf": leaf_box}
    bx0, bx1 = block[0]["x0"], block[-1]["x1"]

    # ---- vertical extent: the main contiguous run of written grid rows -------
    pad = int(0.5 * char_h)
    bprof = text[:, max(lx0, bx0 - pad):min(lx1, bx1 + pad)].sum(axis=1).astype(np.float64)
    rows_all, pitch, gy0 = _fit_grid(bprof, pitch)
    rows_blk, rows_w = _main_row_run(rows_all, pitch)

    # ---- pass 2: columns inside the block, on the final rows ----------------
    rr = _row_runs(text, rows_w, pitch, char_h, lx0, lx1)
    cols = _columns_from_runs(rr, lx0, lx1, char_h)
    _column_char_heights(text, cols, rows_w, pitch)
    block = _select_block(cols, char_h, near=(bx0, bx1))
    if not block:
        block = [{"x0": bx0, "x1": bx1, "fill": 1.0, "peak": 1.0, "char_h": char_h}]
    _classify_columns(block, char_h)

    # ---- pass 3: which grid rows are really written (inside the columns) ---
    # a narrow band around the x-height centre: the ascenders / descenders
    # of the neighbouring lines must not make an empty row look written
    rr_all = _row_runs(text, rows_all, pitch, char_h, lx0, lx1,
                       band=max(0.18, 0.25 * char_h / pitch))
    dens = _letter_density(text, rows_all, pitch, char_h, block)
    for r, runs, d in zip(rows_all, rr_all, dens):
        r["mass"] = _row_column_score(runs, block, d)
        r["letters"] = d
    bx0, bx1 = block[0]["x0"], block[-1]["x1"]
    counts = _row_letter_counts(text, rows_all, pitch, char_h, bx0 - char_h, bx1 + char_h)
    weak = [c >= 3 and sum(min(b, bx1) - max(a, bx0) for a, b in runs if b > bx0 and a < bx1) >= 1.5 * char_h
            for c, runs in zip(counts, rr_all)]
    rows_blk, rows_w = _main_row_run(rows_all, pitch, absolute=0.15, weak=weak, absorb=True)
    if not rows_w:
        wk.warnings.append("No written lines found inside the text block.")
        return {"empty": True, "page_box": (px0, py0, px1, py1), "leaf": leaf_box}
    rr = _row_runs(text, rows_w, pitch, char_h, lx0, lx1)
    cols = _columns_from_runs(rr, lx0, lx1, char_h)
    _column_char_heights(text, cols, rows_w, pitch)
    block = _select_block(cols, char_h, near=(block[0]["x0"], block[-1]["x1"])) or block

    # ---- a neighbouring page's text inside the "leaf": cut at the fold -----
    leaf_box = _cut_leaf_at_foreign_text(wk, leaf_box, cols, block, rows_w, pitch)
    lx0, ly0, lx1, ly1 = leaf_box

    # ---- zones: parts of the block with their own column structure ---------
    zx0 = int(max(lx0, block[0]["x0"] - 4 * char_h))
    zx1 = int(min(lx1, block[-1]["x1"] + 4 * char_h))
    n_cc, lbl_cc, st_cc, _ = cv2.connectedComponentsWithStats(wk.ink_all.astype(np.uint8))
    big = st_cc[:, cv2.CC_STAT_AREA] >= max(6, 0.1 * char_h * char_h)
    big[0] = False
    M_all = _ink_row_matrix(big[lbl_cc], rows_w, pitch, zx0, zx1)
    zone_idx = _segment_zones(rr, zx0, zx1, char_h, M_all=M_all,
                              breaks=_text_pauses(wk, rows_w, pitch, zx0, zx1))

    def finish_block(blk, rows_z, rr_z):
        nz = max(1, len(rows_z))
        min_sup = max(3 if nz >= 6 else 2, int(round(0.25 * nz)))
        st_ = _aligned_edges(rr_z, "start", char_h, min_sup)
        en_ = _aligned_edges(rr_z, "end", char_h, min_sup)
        for e in st_ + en_:
            e["cross"] = _crossings(rr_z, e["x"], char_h)
        _snap_column_edges(blk, st_, en_, char_h, nz)
        _classify_columns(blk, char_h)
        blk = _drop_decoration_columns(blk, text, rows_z, pitch, char_h)
        blk = _drop_marginal_note_columns(blk, rr_z)
        _lines_per_column(blk, rr_z, rows_z, None)
        return blk, st_, en_

    zones = []
    if len(zone_idx) > 1:
        zones = _build_zones(zone_idx, rows_w, rr, text, pitch, char_h, lx0, lx1,
                             (block[0]["x0"], block[-1]["x1"]), finish_block)
    if len(zones) > 1:
        main = max(zones, key=lambda z: len(z["rows"]) * sum(
            c["x1"] - c["x0"] for c in z["columns"] if c["kind"] == "text"))
        block = main["columns"]
        starts, ends = main["starts"], main["ends"]
        span = [{"x0": min(z["columns"][0]["x0"] for z in zones),
                 "x1": max(z["columns"][-1]["x1"] for z in zones)}]
    else:
        zones = []
        block, starts, ends = finish_block(block, rows_w, rr)
        span = block
    base_off, top_off = _baseline_offsets(text, rows_w, pitch, span[0]["x0"], span[-1]["x1"])

    # ---- ruling ---------------------------------------------------------------
    ruling = _analyze_ruling(wk, text, leaf_box, span, rows_all, rows_w, pitch, base_off)
    if zones:
        for z in zones:
            zy0, zy1 = z["rows"][0]["y"] - pitch, z["rows"][-1]["y"] + pitch
            vl = [v for v in ruling["vlines"] if min(v["y1"], zy1) - max(v["y0"], zy0) >= 0.5 * (zy1 - zy0)]
            z["vrules"] = _vertical_structure(z["columns"], vl, char_h)
        vrules = next(z["vrules"] for z in zones if z["columns"] is block)
    else:
        vrules = _vertical_structure(block, ruling["vlines"], char_h)
    pricking = _detect_pricking(wk, leaf_box, span, ruling["ruled_y"], pitch)
    marginalia = _find_marginalia(wk, text, leaf_box, span, rows_w, rows_all, pitch, leaf_mask)

    return {
        "empty": False,
        "page_box": (px0, py0, px1, py1),
        "core": (cx0, cy0, cx1, cy1),
        "leaf": leaf_box,
        "pitch": pitch,
        "rows": rows_blk,
        "rows_all": rows_all,
        "rows_w": rows_w,
        "grid_y0": gy0,
        "baseline_offset": base_off,
        "xheight_top_offset": top_off,
        "starts": starts,
        "ends": ends,
        "columns": block,
        "all_columns": cols,
        "row_runs": rr,
        "ruling": ruling,
        "vrules": vrules,
        "pricking": pricking,
        "marginalia": marginalia,
        "zone_idx": zone_idx,
        "zones": zones,
        "_text": text,
        "_leaf_mask": leaf_mask,
    }


# ---------------------------------------------------------------------------
# ruling
# ---------------------------------------------------------------------------

def _ridge_evidence(wk, axis):
    """Pixels on a thin line darker - or redder - than the parchment on BOTH
    sides across the line. ``axis=1`` looks for vertical lines."""
    L = cv2.GaussianBlur(wk.L, (0, 0), 0.7)
    A = cv2.GaussianBlur(wk.A, (0, 0), 0.7)
    dark = np.zeros_like(L)
    red = np.zeros_like(L)
    for off in (2, 3, 4):
        a, b = np.roll(L, off, axis), np.roll(L, -off, axis)
        dark = np.maximum(dark, np.minimum(a, b) - L)
        aa, bb = np.roll(A, off, axis), np.roll(A, -off, axis)
        red = np.maximum(red, A - np.maximum(aa, bb))
    ev = (dark > 3.0) | (red > 2.0)
    ink_lines = wk.vlines if axis == 1 else wk.hlines
    return ev | ink_lines, dark, red


def _line_color(dark, red, ys, xs):
    if len(ys) == 0:
        return {"depth": 0.0, "redness": 0.0}
    return {"depth": float(np.median(dark[ys, xs])), "redness": float(np.median(red[ys, xs]))}


def _detect_vertical_rules(wk, ev, dark, red, valid, y0, y1, x0, x1):
    char_h = wk.char_h
    sub = ev[y0:y1, x0:x1]
    vs = valid[y0:y1, x0:x1]
    if sub.size == 0:
        return []
    cont = (sub & vs).sum(0) / np.maximum(vs.sum(0), 1)
    # a line hidden under the script on most of its length shows too
    # little to judge (dense print: only a few pixels between the letters)
    cont[vs.sum(0) < 0.2 * vs.shape[0]] = 0.0
    z = _local_z(cont, 4 * char_h)
    lines = []
    for p in _peaks(z, 5.0, max(2, int(0.5 * char_h))):
        if cont[p] < 0.3:
            continue
        a, b = max(0, p - 1), min(sub.shape[1], p + 2)
        col = sub[:, a:b].any(axis=1) | ~vs[:, p]
        k = max(5, int(3 * char_h))
        colf = np.convolve(col.astype(float), np.ones(k) / k, mode="same") > 0.35
        runs = _runs(colf)
        if not runs:
            continue
        ra, rb = max(runs, key=lambda ab: ab[1] - ab[0])
        yy = np.arange(y0 + ra, y0 + rb)
        xx = np.full_like(yy, p + x0)
        on = ev[yy, xx]
        # a ruled line shows along much of its length (between the lines,
        # in the margins); the frame of a woodcut or of an initial is short,
        # and the text around it does not make it a line down the page
        if sub[ra:rb, a:b].any(axis=1).mean() < 0.3:
            continue
        lines.append({"x": float(p + x0), "y0": float(y0 + ra), "y1": float(y0 + rb),
                      "continuity": float(cont[p]), "z": float(z[p]),
                      **_line_color(dark, red, yy[on], xx[on])})
    return lines


def _horizontal_candidates(wk, ev, valid, y0, y1, x0, x1, pitch):
    sub = ev[y0:y1, x0:x1]
    vs = valid[y0:y1, x0:x1]
    if sub.size == 0:
        return np.zeros(0), []
    cont = (sub & vs).sum(1) / np.maximum(vs.sum(1), 1)
    cont[vs.sum(1) < 0.2 * vs.shape[1]] = 0.0
    z = _local_z(cont, 4 * pitch)
    out = []
    for p in _peaks(z, 5.0, max(2, int(0.3 * pitch))):
        if cont[p] >= 0.3:
            out.append({"y": float(p + y0), "continuity": float(cont[p]), "z": float(z[p])})
    full = np.zeros(ev.shape[0])
    full[y0:y1] = cont
    return full, out


def _span_continuity(ev, valid, y, xa, xb):
    """Share of [xa, xb) along row y (+-1 px) that shows a line."""
    if xb - xa < 3:
        return 0.0
    y = int(round(y))
    a, b = max(0, y - 1), min(ev.shape[0], y + 2)
    seg = ev[a:b, xa:xb].any(axis=0)
    vs = valid[a:b, xa:xb].all(axis=0)
    n = vs.sum()
    return float((seg & vs).sum() / n) if n >= 3 else 0.0


def _decoration_share(ink_all, y, half, xa, xb):
    """Share of [xa, xb) with ink within +-half px of row y. In a margin
    full of penwork every straight stroke would pass for a ruled line."""
    if xb - xa < 3:
        return 0.0
    yi = int(round(y))
    H = ink_all.shape[0]
    above = ink_all[max(0, int(y - half)):max(0, yi - 2), xa:xb]
    below = ink_all[min(H, yi + 3):min(H, int(y + half) + 1), xa:xb]
    hit = np.zeros(xb - xa, bool)
    for part in (above, below):
        if part.size:
            hit |= part.any(axis=0)
    return float(hit.mean())


def _analyze_ruling(wk, text, leaf_box, block, rows_all, rows_w, pitch, base_off):
    char_h = wk.char_h
    lx0, ly0, lx1, ly1 = leaf_box
    edge = max(3, int(0.6 * char_h))      # ignore the leaf's own edge
    bx0, bx1 = block[0]["x0"], block[-1]["x1"]
    # every thick piece of ink is no ruling: the script, but also whole
    # printed lines whose letters touch (too long to pass for letters)
    n_cc, lbl_cc, st_cc, _ = cv2.connectedComponentsWithStats(wk.ink_all.astype(np.uint8))
    tmin = max(5, 0.5 * char_h)
    thick = (st_cc[:, cv2.CC_STAT_HEIGHT] >= tmin) & (st_cc[:, cv2.CC_STAT_WIDTH] >= tmin) \
        & (st_cc[:, cv2.CC_STAT_AREA] >= 0.1 * char_h * char_h)
    thick[0] = False
    kd = _odd(max(3, 0.25 * char_h))   # the grey halo around the strokes too
    inkd = cv2.dilate((text | thick[lbl_cc]).astype(np.uint8), np.ones((kd, kd), np.uint8)) > 0
    valid = ~inkd
    # a ruled line shows between the words and past the line ends, away
    # from the strokes; the edges of the letters themselves make "ridges"
    # all along a printed line
    kf = _odd(max(3, 0.6 * char_h))
    far_h = ~(cv2.dilate(inkd.astype(np.uint8), np.ones((1, kf), np.uint8)) > 0)
    far_v = ~(cv2.dilate(inkd.astype(np.uint8), np.ones((kf, 1), np.uint8)) > 0)
    # in the margins decoration (penwork, borders) must not pass for a line
    alld = cv2.dilate(wk.ink_all.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    valid_m = ~alld
    ty0 = int(max(ly0 + edge, rows_w[0]["y"] - 2 * pitch))
    ty1 = int(min(ly1 - edge, rows_w[-1]["y"] + 2 * pitch))

    # -- vertical ------------------------------------------------------------
    ev_v, dark_v, red_v = _ridge_evidence(wk, 1)
    vedge = max(edge, int(1.5 * char_h))
    vx0 = int(max(lx0 + vedge, bx0 - 6 * char_h))
    vx1 = int(min(lx1 - vedge, bx1 + 6 * char_h))
    vlines = _detect_vertical_rules(wk, ev_v, dark_v, red_v, far_v, ty0, ty1, vx0, vx1)
    span = max(1.0, rows_w[-1]["y"] - rows_w[0]["y"])
    vlines = [v for v in vlines if (min(v["y1"], rows_w[-1]["y"]) - max(v["y0"], rows_w[0]["y"])) >= 0.4 * span]

    # -- horizontal ------------------------------------------------------------
    ev_h, dark_h, red_h = _ridge_evidence(wk, 0)
    hy0, hy1 = ly0 + edge, ly1 - edge
    cont_h, hcands = _horizontal_candidates(wk, ev_h, far_h, hy0, hy1, bx0, bx1, pitch)
    k_first, k_last = rows_w[0]["k"], rows_w[-1]["k"]
    by_k = {r["k"]: r for r in rows_all}
    gy = {r["k"]: r["y"] for r in rows_all}

    def k_of(y):
        ks = list(gy.keys())
        return min(ks, key=lambda k: abs(gy[k] + base_off - y))

    on_grid = []
    for c in hcands:
        k = k_of(c["y"])
        res = c["y"] - (gy[k] + base_off)
        if abs(res) <= 0.3 * pitch:
            on_grid.append((k, res, c))
    near_text = [t for t in on_grid if k_first - 1 <= t[0] <= k_last + 1]
    grid_visible = len(near_text) >= max(3, int(0.3 * len(rows_w)))
    delta = float(np.median([t[1] for t in near_text])) if near_text else 0.0
    ruled_y = {}
    win = max(1, int(round(0.2 * pitch)))
    cand_ys = np.array([c["y"] for c in hcands]) if hcands else np.zeros(0)
    for k in gy:
        y = gy[k] + base_off + delta
        if len(cand_ys):
            j = int(np.argmin(np.abs(cand_ys - y)))
            if abs(cand_ys[j] - y) <= win:
                ruled_y[k] = float(cand_ys[j])
                continue
        a, b = int(max(0, round(y) - win)), int(min(len(cont_h), round(y) + win + 1))
        if b - a >= 3 and cont_h[a:b].max() > 0:
            ruled_y[k] = float(a + int(np.argmax(cont_h[a:b])))
        else:
            ruled_y[k] = float(y)
    if grid_visible:
        base_off = base_off + delta  # the ruling *is* the baseline
    ref_cont = float(np.median([t[2]["continuity"] for t in near_text])) if near_text else 0.0

    ruled_ks = set()
    if grid_visible:
        for k, y in ruled_y.items():
            if not (hy0 <= y < hy1):
                continue
            c = float(cont_h[max(0, int(round(y)) - 1):int(round(y)) + 2].max())
            if c >= max(0.25, 0.5 * ref_cont):
                ruled_ks.add(k)
    # frame lines: strong full-width lines on the grid just outside the text
    edge2 = 2.0 * char_h
    for k, res, c in on_grid:
        if not (ly0 + edge2 <= c["y"] <= ly1 - edge2):
            continue  # the leaf's own top / bottom edge
        if c["continuity"] >= 0.3 and k_first - 3 <= k <= k_last + 8:
            ruled_ks.add(k)
    # keep the cluster of ruled rows that holds the text
    k_top, k_bot = k_first, k_last
    if ruled_ks:
        ks = sorted(ruled_ks)
        above = [k for k in ks if k_first - 3 <= k < k_first]
        below = [k for k in ks if k_last < k <= k_last + 8]
        if above:
            k_top = min(above)
        if below:
            k_bot = max(below)
    above_top = None
    if grid_visible:
        above_top = not (k_top < k_first)
    k_text_top = k_top if (above_top is None or above_top) else k_top + 1
    n_lines = k_bot - k_text_top + 1

    # -- through lines ---------------------------------------------------------
    hrules = []
    ml0, ml1 = lx0 + edge, int(bx0 - 0.6 * char_h)
    mr0, mr1 = int(bx1 + 0.6 * char_h), lx1 - edge
    marg_ok = (ml1 - ml0 >= 1.5 * char_h) or (mr1 - mr0 >= 1.5 * char_h)
    for k in range(k_top, k_bot + 1):
        if not (grid_visible or k in ruled_ks):
            continue
        y = ruled_y[k]
        cl = _span_continuity(ev_h & ~alld, valid_m, y, ml0, ml1)
        cr = _span_continuity(ev_h & ~alld, valid_m, y, mr0, mr1)
        if _decoration_share(wk.ink_all, y, 0.5 * pitch, ml0, ml1) > 0.25:
            cl = 0.0
        if _decoration_share(wk.ink_all, y, 0.5 * pitch, mr0, mr1) > 0.25:
            cr = 0.0
        through = marg_ok and max(cl, cr) >= 0.7
        x_from = lx0 if cl >= 0.7 else bx0
        x_to = lx1 if cr >= 0.7 else bx1
        ys = int(round(y))
        on = np.nonzero(ev_h[ys, bx0:bx1])[0] + bx0
        col = _line_color(dark_h, red_h, np.full_like(on, ys), on)
        hrules.append({"k": k, "y": float(y), "x0": float(x_from), "x1": float(x_to),
                       "through": bool(through), "left": cl, "right": cr,
                       "continuity": float(cont_h[ys]) if 0 <= ys < len(cont_h) else 0.0, **col})

    # -- how was it ruled ------------------------------------------------------
    seen = [h for h in hrules if h["continuity"] >= 0.25] + vlines

    def ruled_v(v):
        # a ruled vertical runs on above the first / below the last line of
        # text (or is drawn in colour); the frame of a woodcut or the
        # straight edge of justified print stops with the text
        if v["redness"] >= 2.5:
            return True
        x = int(round(v["x"]))
        ya = (int(ty0), int(rows_w[0]["y"] - 0.8 * pitch))
        yb = (int(rows_w[-1]["y"] + 0.6 * pitch), int(ty1))
        best = 0.0
        for a_, b_ in (ya, yb):
            if b_ - a_ >= 3:
                best = max(best, float(ev_v[a_:b_, max(0, x - 1):x + 2].any(axis=1).mean()))
        return best >= 0.5

    vlines = [v for v in vlines if ruled_v(v)]
    seen = [h for h in hrules if h["continuity"] >= 0.25] + vlines
    method = None
    color = None
    if grid_visible or len(vlines) >= 2 or any(h["through"] for h in hrules):
        redness = float(np.median([s["redness"] for s in seen])) if seen else 0.0
        depth = float(np.median([s["depth"] for s in seen])) if seen else 0.0
        if redness >= 2.5:
            method, color = "ink", "red"
        elif depth >= 9.0:
            method, color = "ink", "brown/black"
        else:
            method, color = "plummet", "grey"

    return {
        "grid_visible": grid_visible,
        "delta": delta,
        "baseline_offset": base_off,
        "k_top": k_top,
        "k_bot": k_bot,
        "k_first": k_first,
        "k_last": k_last,
        "n_lines": n_lines,
        "ruled_y": {int(k): float(ruled_y[k]) for k in range(k_top - 1, k_bot + 2) if k in ruled_y},
        "written_above_top_line": above_top,
        "hrules": hrules,
        "vlines": vlines,
        "method": method,
        "color": color,
        "candidates_h": hcands,
    }


# ---------------------------------------------------------------------------
# columns
# ---------------------------------------------------------------------------

def _cover_profile(row_runs, x0, x1):
    cr = np.zeros(x1 - x0, np.float64)
    for runs in row_runs:
        for a, b in runs:
            cr[max(0, a - x0):max(0, b - x0)] += 1
    return cr / max(1, len(row_runs))


def _split_valleys(sm, a, b, char_h, depth=0.45):
    """Split [a,b) at deep valleys of the cover profile (initial columns,
    the gap before a column of marks, ...)."""
    m = max(2, int(0.5 * char_h))
    if b - a < 2 * m + 3:
        return [(a, b)]
    seg = sm[a:b]
    win = max(3, int(3 * char_h))
    best = None
    for i in range(m, len(seg) - m):
        if not (seg[i] <= seg[i - 1] and seg[i] <= seg[i + 1]):
            continue
        lp = float(np.percentile(seg[max(0, i - win):i], 90))
        rp = float(np.percentile(seg[i + 1:i + 1 + win], 90))
        ref = min(lp, rp)
        if ref < 0.45:
            continue
        ratio = seg[i] / ref
        # two wide parts are two columns only if (almost) no line crosses
        # between them; word gaps of justified or letter-spaced lines that
        # happen to line up still leave many lines crossing. A narrow part
        # (initials, numbers) may be split off at a shallower valley.
        wide = min(i, len(seg) - i) >= 4 * char_h
        if wide and seg[i] > 0.4:
            continue
        if ratio < depth and (best is None or ratio < best[1]):
            best = (i, ratio)
    if best is None:
        return [(a, b)]
    i = best[0]
    return _split_valleys(sm, a, a + i, char_h, depth) + _split_valleys(sm, a + i, b, char_h, depth)


def _split_is_column(row_runs, X, pa, b, char_h, word_gap):
    """Is the valley at X (between pieces [pa, X) and [X, b), absolute px)
    really the edge between two columns?

    * two wide parts: the lines of the right part must *start* at its left
      edge (a column is ruled there); prose whose short lines end in the
      middle has no such edge,
    * a narrow part (initials, numbers, marks) is split off at any valley
      the cover profile shows."""
    wide = min(X - pa, b - X) >= 4 * char_h
    m = 0.5 * char_h
    if wide:
        n_in = n_start = 0
        for runs in row_runs:
            rs = [r for r in runs if r[1] > X and r[0] < b]
            if not rs:
                continue
            n_in += 1
            s0 = min(r[0] for r in rs)
            if X - m <= s0 <= X + 3 * char_h:
                n_start += 1
        return n_in > 0 and n_start >= 0.4 * n_in
    return True


def _merge_false_narrow(cols, row_runs, char_h, strict=False):
    """Undo the split of a narrow column off its neighbour when it is no
    column at all - the first words of repeated, justified lines whose word
    gaps line up. A real narrow column is one of:
      * set apart by more white than an ordinary word gap,
      * written in a larger module (initials),
      * filled on lines where its neighbour is empty (calendar numbers).
    ``strict``: every boundary is checked, wide columns too, and the white
    between them must be >= 1.2 char_h (used inside the zones of a mixed
    page, where few lines make chance alignments of word gaps likely)."""
    if len(cols) < 2:
        return cols
    wg = _word_gap(row_runs, char_h)
    m = 0.5 * char_h

    def real(n, w):
        nh, wh = n.get("char_h") or 0, w.get("char_h") or 0
        if nh and wh and nh >= 1.5 * wh:
            return True
        X = n["x1"] if n["x0"] < w["x0"] else n["x0"]   # boundary between them
        gaps, alone, has, both, crossing = [], 0, 0, 0, 0
        for runs in row_runs:
            in_n = any(r[1] > n["x0"] and r[0] < n["x1"] for r in runs)
            in_w = any(r[1] > w["x0"] and r[0] < w["x1"] for r in runs)
            if not in_n:
                continue
            has += 1
            if not in_w:
                alone += 1
                continue
            both += 1
            if any(r0 < X - m and r1 > X + m for r0, r1 in runs):
                crossing += 1
                continue
            lo, hi = sorted((n, w), key=lambda c: c["x0"])
            left = [r1 for r0, r1 in runs if lo["x0"] < r1 <= lo["x1"] + m]
            right = [r0 for r0, r1 in runs if hi["x0"] - m <= r0 < hi["x1"]]
            if left and right:
                gaps.append(min(right) - max(left))
        if has and alone >= 0.25 * has:
            return True
        if len(gaps) < 3:
            return True
        g = float(np.median(gaps))
        if strict:
            # a gutter: no line crosses it, and it is no narrower than the
            # word gaps (letter-spaced lines have very wide ones)
            return crossing <= 0.1 * max(1, both) and g >= max(1.0 * char_h, 1.05 * wg)
        return g >= max(0.6 * char_h, 1.3 * wg)

    out = [dict(cols[0])]
    for c in cols[1:]:
        p = out[-1]
        if c["x0"] - p["x1"] > 1.5 * char_h:   # a clear gap: never merged
            out.append(dict(c))
            continue
        wp, wc = p["x1"] - p["x0"], c["x1"] - c["x0"]
        narrow, wide = (p, c) if wp < wc else (c, p)
        if (strict or narrow["x1"] - narrow["x0"] < 4 * char_h) and not real(narrow, wide):
            p["x1"] = c["x1"]
            p["fill"] = max(p["fill"], c["fill"])
            p["peak"] = max(p["peak"], c["peak"])
            p["char_h"] = wide.get("char_h") or p.get("char_h")
            continue
        out.append(dict(c))
    return out


def _word_gap(row_runs, char_h):
    g = []
    for runs in row_runs:
        g += [b0 - a1 for (_, a1), (b0, _) in zip(runs, runs[1:]) if b0 - a1 < 3 * char_h]
    return float(np.median(g)) if g else 0.5 * char_h


def _columns_from_runs(row_runs, x0, x1, char_h):
    cr = _cover_profile(row_runs, x0, x1)
    sm = gaussian_filter1d(cr, max(1.0, 0.15 * char_h))
    wg = _word_gap(row_runs, char_h)
    pieces = []
    for a, b in _runs(sm > 0.12):
        if b - a >= max(2, 0.3 * char_h):
            seq = _split_valleys(sm, a, b, char_h)
            merged = [list(seq[0])]
            for i, (pa, pb) in enumerate(seq[1:], 1):
                right_end = seq[i][1]
                if _split_is_column(row_runs, pa + x0, merged[-1][0] + x0, right_end + x0, char_h, wg):
                    merged.append([pa, pb])
                else:
                    merged[-1][1] = pb
            pieces.extend(tuple(p) for p in merged)
    cols = []
    for a, b in pieces:
        seg = sm[a:b]
        plateau = float(np.percentile(seg, 80))
        idx = np.where(seg >= 0.35 * plateau)[0]
        if len(idx) == 0:
            continue
        a2, b2 = a + int(idx[0]), a + int(idx[-1]) + 1
        cols.append({"x0": int(a2 + x0), "x1": int(b2 + x0), "fill": plateau,
                     "peak": float(seg.max())})
    return cols


def _column_char_heights(text, cols, rows, pitch):
    """Median script height per column (marginal notes are smaller)."""
    if not cols or not rows:
        return
    y0 = int(max(0, rows[0]["y"] - pitch))
    y1 = int(min(text.shape[0], rows[-1]["y"] + pitch))
    n, lbl, st, cen = cv2.connectedComponentsWithStats(text[y0:y1].astype(np.uint8))
    hh = st[1:, cv2.CC_STAT_HEIGHT]
    ar = st[1:, cv2.CC_STAT_AREA]
    cx = cen[1:, 0]
    for c in cols:
        sel = (cx >= c["x0"]) & (cx < c["x1"]) & (ar >= 10)
        c["char_h"] = float(np.median(hh[sel])) if sel.sum() >= 3 else 0.0


def _select_block(cols, char_h, near=None):
    """The text block: the strongest column plus the columns that touch it."""
    cand = [i for i, c in enumerate(cols) if c["peak"] >= 0.3]
    if not cand:
        return []
    if near is not None:
        nx0, nx1 = near
        inside = [i for i in cand if cols[i]["x1"] > nx0 - char_h and cols[i]["x0"] < nx1 + char_h]
        cand = inside or cand
    main = max(cand, key=lambda i: (cols[i]["x1"] - cols[i]["x0"]) * cols[i]["fill"])
    ref_h = cols[main].get("char_h") or char_h

    def ok(c):
        if c["peak"] < 0.3:
            return False
        ch = c.get("char_h") or 0
        # marginal notes and glosses are written in a smaller module
        if ch and ch < 0.7 * ref_h and c["fill"] < 0.6:
            return False
        return True

    def max_gap(a, b):
        # the gutter between two columns of text is wider than the gap
        # before an initial or a column of marks (but far narrower than the
        # margins + fold between the two pages of an opening)
        return _column_gap_limit(a, b, char_h, ref_h)

    block = [main]
    i = main - 1
    while i >= 0 and cols[i + 1]["x0"] - cols[i]["x1"] <= max_gap(cols[i], cols[i + 1]) and ok(cols[i]):
        block.insert(0, i)
        i -= 1
    i = main + 1
    while i < len(cols) and cols[i]["x0"] - cols[i - 1]["x1"] <= max_gap(cols[i - 1], cols[i]) and ok(cols[i]):
        block.append(i)
        i += 1
    return [dict(cols[i]) for i in block]


def _text_like(c, char_h, ref_h):
    ch = c.get("char_h") or ref_h
    return (c["x1"] - c["x0"] >= 5 * char_h and c["fill"] >= 0.45
            and 0.7 * ref_h <= ch <= 1.45 * ref_h)


def _column_gap_limit(a, b, char_h, ref_h):
    if _text_like(a, char_h, ref_h) and _text_like(b, char_h, ref_h):
        return 6.0 * char_h
    return 2.5 * char_h


def _letter_density(text, rows, pitch, char_h, block):
    """Letter-sized components per char-height of text-column width, per row.
    Script is a dense string of letter-sized shapes; the penwork of a large
    initial, a stain or a torn edge that reaches into a row is not."""
    text_cols = [c for c in block if c.get("kind") == "text"] or block
    n, lbl, st, cen = cv2.connectedComponentsWithStats(text.astype(np.uint8))
    hh, ww = st[1:, cv2.CC_STAT_HEIGHT], st[1:, cv2.CC_STAT_WIDTH]
    cx, cy = cen[1:, 0], cen[1:, 1]
    letter = (hh >= 0.5 * char_h) & (hh <= 2.2 * char_h) & (ww <= 4 * char_h)
    incol = np.zeros(len(cx), bool)
    for c in text_cols:
        incol |= (cx >= c["x0"]) & (cx < c["x1"])
    sel = letter & incol
    width_ch = max(1.0, sum(c["x1"] - c["x0"] for c in text_cols) / char_h)
    ys = cy[sel]
    return [float((np.abs(ys - r["y"]) < 0.3 * pitch).sum() / width_ch) for r in rows]


def _row_column_score(runs, block, letters=1.0):
    """How 'written' a grid row is, judged inside the text block only:
    the share of the text columns' width it covers, or - for calendar-like
    pages whose text column is mostly empty - the share of narrow columns
    that have an entry on this row."""
    text_cols = [c for c in block if c.get("kind") == "text"] or block
    narrow = [c for c in block if c.get("kind") == "narrow"]
    tw = sum(c["x1"] - c["x0"] for c in text_cols) or 1
    cov = 0
    for c in text_cols:
        for a, b in runs:
            cov += max(0, min(b, c["x1"]) - max(a, c["x0"]))
    score = cov / tw
    if letters < 0.2:
        score *= 0.3
    if len(narrow) >= 2:
        hit = sum(1 for c in narrow if any(min(b, c["x1"]) - max(a, c["x0"]) > 0 for a, b in runs))
        score = max(score, 0.3 * hit / len(narrow) if hit >= 0.5 * len(narrow) else 0)
    return float(score)


def _cut_leaf_at_foreign_text(wk, leaf_box, cols, block, rows_w, pitch):
    """If text that does not belong to this page (the facing page of an
    opening, a leaf showing through a gap) lies inside the leaf outline,
    the outline crossed the fold. Move that edge to the strongest vertical
    step in brightness between the foreign text and our text block."""
    lx0, ly0, lx1, ly1 = leaf_box
    char_h = wk.char_h
    bx0, bx1 = block[0]["x0"], block[-1]["x1"]
    y0 = int(max(0, rows_w[0]["y"] - pitch))
    y1 = int(min(wk.L.shape[0], rows_w[-1]["y"] + pitch))
    ref_h = max((c.get("char_h") or 0) for c in block) or char_h
    prof = gaussian_filter1d(np.median(wk.L[y0:y1, :], axis=0), max(1.0, 0.3 * char_h))
    grad = np.abs(np.gradient(prof))
    for c in cols:
        if c in block or c["peak"] < 0.3 or (c.get("char_h") or 0) < 0.7 * ref_h:
            continue
        if c["x1"] <= bx0 - 2.5 * char_h and c["x0"] >= lx0:
            a, b = int(c["x1"] + 0.3 * char_h), int(bx0 - 1.0 * char_h)
            if b > a:
                lx0 = max(lx0, a + int(np.argmax(grad[a:b])))
        elif c["x0"] >= bx1 + 2.5 * char_h and c["x1"] <= lx1:
            a, b = int(bx1 + 1.0 * char_h), int(c["x0"] - 0.3 * char_h)
            if b > a:
                lx1 = min(lx1, a + int(np.argmax(grad[a:b])) + 1)
    return (lx0, ly0, lx1, ly1)


def _drop_marginal_note_columns(block, row_runs):
    """A narrow "column" at the edge of the block that is written on one
    short stretch of lines only is a marginal note (a gloss, a reference),
    not a column of the layout: initials, calendar numbers or marks come back
    all down the page. Marginal notes are counted separately (marginalia)."""
    n = len(row_runs)
    if n < 4 or len(block) < 2:
        return block

    def is_note(c):
        if c.get("kind") != "narrow":
            return False
        hit = [any(min(b, c["x1"]) - max(a, c["x0"]) > 0 for a, b in runs) for runs in row_runs]
        idx = [i for i, h in enumerate(hit) if h]
        if not idx:
            return False
        # one stretch (gaps of a single line allowed) over a minority of lines
        stretches = 1 + sum(1 for a, b in zip(idx, idx[1:]) if b - a > 2)
        return stretches == 1 and (idx[-1] - idx[0] + 1) <= min(0.6 * n, 8)

    block = list(block)
    while len(block) > 1 and is_note(block[0]):
        block.pop(0)
    while len(block) > 1 and is_note(block[-1]):
        block.pop()
    return block


def _drop_decoration_columns(block, text, rows_w, pitch, char_h):
    """A narrow 'column' at the edge of the block whose rows rarely hold a
    letter-sized shape is the penwork of a large initial (or a border), not a
    column of script: calendar numbers, initials, marks all are letters."""
    n, lbl, st, cen = cv2.connectedComponentsWithStats(text.astype(np.uint8))
    hh, ww = st[1:, cv2.CC_STAT_HEIGHT], st[1:, cv2.CC_STAT_WIDTH]
    cx, cy = cen[1:, 0], cen[1:, 1]
    letter = (hh >= 0.5 * char_h) & (hh <= 2.2 * char_h) & (ww <= 4 * char_h)

    def letter_ratio(c):
        incol = (cx >= c["x0"]) & (cx < c["x1"])
        any_, let = 0, 0
        for r in rows_w:
            m = incol & (np.abs(cy - r["y"]) < 0.4 * pitch)
            any_ += bool(m.any())
            let += bool((m & letter).any())
        return let / max(1, any_)

    block = list(block)
    while len(block) > 1 and block[0]["kind"] == "narrow" and letter_ratio(block[0]) < 0.75:
        block.pop(0)
    while len(block) > 1 and block[-1]["kind"] == "narrow" and letter_ratio(block[-1]) < 0.75:
        block.pop()
    return block


def _main_row_run(rows, pitch, max_gap=2, absolute=None, weak=None, absorb=False):
    """Rows of the text block: the heaviest group of written grid rows in
    which consecutive written rows are at most ``max_gap`` empty rows apart.
    Running titles, folio numbers, catchwords and stains below the text are
    separated from it by more empty rows and drop out.

    ``weak`` (one bool per row) marks rows that hold a few letters but too
    little ink to count on their own - faded lines, short lines. They never
    start a group, but a short gap (<= max_gap + 2 rows) made only of them
    does not end one either, and
    inside the group they count as written."""
    if not rows:
        return [], []
    mass = np.array([r["mass"] for r in rows])
    if absolute is not None:
        written = mass >= absolute
    else:
        ref = np.percentile(mass[mass > 0], 75) if (mass > 0).any() else 0
        written = mass > 0.18 * ref
    weak = np.zeros(len(rows), bool) if weak is None else np.asarray(weak, bool) & ~written
    groups, cur, gap, gap_empty = [], [], 0, 0
    for i, wv in enumerate(written):
        if wv:
            if cur and (gap_empty > max_gap or gap > max_gap + 2):
                groups.append(cur)
                cur = []
            cur.append(i)
            gap, gap_empty = 0, 0
        elif cur:
            gap += 1
            gap_empty += 0 if weak[i] else 1
    if cur:
        groups.append(cur)
    if not groups:
        return [], []
    bi = max(range(len(groups)), key=lambda j: mass[groups[j]].sum())
    i0, i1 = groups[bi][0], groups[bi][-1]
    # another substantial group of lines (>= 3) not far away is more text of
    # the same page after a wide pause (a title, a heading) - a running
    # title, a folio number or a catchword is a line or two
    def script_like(g):
        # letter-sized shapes on most of its rows (wood grain, a carpet or a
        # stain beside the page is no text)
        return np.mean([rows[i].get("letters", 1.0) for i in g]) >= 0.25

    j = bi - 1
    while absorb and j >= 0 and len(groups[j]) >= 3 and i0 - groups[j][-1] <= 10 and script_like(groups[j]):
        i0 = groups[j][0]
        j -= 1
    j = bi + 1
    while absorb and j < len(groups) and len(groups[j]) >= 3 and groups[j][0] - i1 <= 10 and script_like(groups[j]):
        i1 = groups[j][-1]
        j += 1
    blk = rows[i0:i1 + 1]
    for r in blk:
        i = rows.index(r)
        r["written"] = bool(written[i] or weak[i])
    return blk, [r for r in blk if r["written"]]


def _row_letter_counts(text, rows, pitch, char_h, x0, x1, win=0.5):
    """Letter-sized components centred within +-win*pitch of each row,
    inside [x0, x1). The window is wide on purpose: a heading in a larger
    module sits between two grid rows."""
    n, lbl, st, cen = cv2.connectedComponentsWithStats(text.astype(np.uint8))
    hh, ww = st[1:, cv2.CC_STAT_HEIGHT], st[1:, cv2.CC_STAT_WIDTH]
    cx, cy = cen[1:, 0], cen[1:, 1]
    sel = (hh >= 0.4 * char_h) & (hh <= 2.2 * char_h) & (ww <= 4 * char_h) & (cx >= x0) & (cx < x1)
    ys = cy[sel]
    return [int((np.abs(ys - r["y"]) < win * pitch).sum()) for r in rows]


# ---------------------------------------------------------------------------
# zones: parts of the page with a different column structure
# ---------------------------------------------------------------------------

def _row_matrix(row_runs, x0, x1):
    M = np.zeros((len(row_runs), max(1, x1 - x0)), bool)
    for i, runs in enumerate(row_runs):
        for a, b in runs:
            M[i, max(0, a - x0):max(0, b - x0)] = True
    return M


def _edge_spread(M, rows, x, side, char_h, toward):
    """How ragged the text edge next to a gutter at x is: the robust spread
    of where each row's ink starts (toward=+1, right of x) or ends (-1)."""
    W = M.shape[1]
    pos = []
    for r in rows:
        if toward > 0:
            seg = np.nonzero(M[r, x:min(W, x + side)])[0]
            if len(seg):
                pos.append(seg[0])
        else:
            seg = np.nonzero(M[r, max(0, x - side):x])[0]
            if len(seg):
                pos.append(seg[-1])
    if len(pos) < 3:
        return float("inf")
    pos = np.array(pos, float)
    return float(np.median(np.abs(pos - np.median(pos)))) * 1.4826


def _gutter_channels(M, char_h, min_rows=3, M_all=None):
    """Vertical white channels between columns: x-bands at least ~0.8
    char_h wide that a run of >= min_rows consecutive rows leaves empty,
    while the same rows have text on both sides, and at least one side of
    the channel is a straight edge (lines of a column start - or end - at
    the same x; word gaps that happen to line up have ragged sides).
    ``M_all`` (optional) marks *any* ink, pictures and initials included:
    the space beside a woodcut is not a gutter.
    Returns [{"a", "b", "r0", "r1"}] (x-band [a, b) in M's columns, rows
    [r0, r1))."""
    n, W = M.shape
    if n < min_rows:
        return []
    h = max(1, int(round(0.4 * char_h)))
    k = np.ones((1, 2 * h + 1), np.uint8)
    blank = ~(cv2.dilate(M.astype(np.uint8), k) > 0)   # no ink within +-h
    if M_all is not None:
        blank &= ~(cv2.dilate(M_all.astype(np.uint8), k) > 0)
    side = int(8 * char_h)          # a wide gutter: text may be far
    # text within `side` px on each side, per row and x
    cs = np.concatenate([np.zeros((n, 1)), np.cumsum(M, axis=1)], axis=1)
    xs = np.arange(W)
    lft = cs[:, np.clip(xs - h, 0, W)] - cs[:, np.clip(xs - h - side, 0, W)]
    rgt = cs[:, np.clip(xs + h + side + 1, 0, W)] - cs[:, np.clip(xs + h + 1, 0, W)]
    # text beside the gutter: on each side in a good share of its rows, and
    # on at least one side in most of them (the cells of a table are often
    # empty; a short line or a picture beside it does not interrupt it)
    has_l = lft >= 0.75 * char_h
    has_r = rgt >= 0.75 * char_h
    sided = has_l | has_r
    # one row reaching into a gutter (a long word, a flourish) does not end it
    if n >= 3:
        both = has_l & has_r
        blank[1:-1] |= blank[:-2] & blank[2:] & both[:-2] & both[2:]
    C = np.zeros_like(blank)
    for x in range(W):
        for r0, r1 in _runs(blank[:, x]):
            if r1 - r0 < min_rows:
                continue
            s = sided[r0:r1, x]
            if s.mean() < 0.6 or has_l[r0:r1, x].mean() < 0.3 or has_r[r0:r1, x].mean() < 0.3:
                continue
            # trim rows at the ends without text beside (empty / heading rows)
            idx = np.nonzero(s)[0]
            r0, r1 = r0 + idx[0], r0 + idx[-1] + 1
            if r1 - r0 >= min_rows:
                C[r0:r1, x] = True
    # the dilation shrank each band by h on both sides; a gutter between
    # columns is wider than a word gap
    min_w = max(1, int(round(1.1 * char_h)) - 2 * h)
    ncomp, lbl = cv2.connectedComponents(C.astype(np.uint8), connectivity=4)
    chans = []
    for i in range(1, ncomp):
        m = lbl == i
        wr = m.sum(axis=1)               # channel width per row
        if wr.max() < min_w:
            continue
        good = wr >= max(min_w, 0.5 * np.median(wr[wr > 0]))
        # two gutters joined by a thin bridge (beside a short heading) are
        # two channels: every run of rows where the channel is wide counts
        for r0, r1 in _runs(good):
            if r1 - r0 < min_rows:
                continue
            cols_ = np.nonzero(m[r0:r1].mean(axis=0) >= 0.5)[0]
            if len(cols_) == 0:
                continue
            a, b = int(cols_[0]), int(cols_[-1]) + 1
            rows = range(r0, r1)
            straight = min(_edge_spread(M, rows, b, side, char_h, +1),
                           _edge_spread(M, rows, a, side, char_h, -1))
            if straight > 0.6 * char_h:
                continue
            chans.append({"a": a, "b": b, "r0": int(r0), "r1": int(r1)})
    return chans


def _ink_row_matrix(ink, rows, pitch, x0, x1, band=0.3):
    """Per row: x where there is any ink within +-band*pitch of the row."""
    H = ink.shape[0]
    half = max(1, int(band * pitch))
    M = np.zeros((len(rows), max(1, x1 - x0)), bool)
    for i, r in enumerate(rows):
        y = int(r["y"])
        M[i] = ink[max(0, y - half):min(H, y + half + 1), x0:x1].any(axis=0)
    return M


def _build_zones(zone_idx, rows_w, rr, text, pitch, char_h, lx0, lx1, near, finish_block):
    """Columns of every zone. A short zone (<= 3 lines) whose gutters all
    line up with the gutters of the zone next to it - the header rows of a
    table - is part of that zone."""

    def make(i0, i1):
        rows_z, rr_z = rows_w[i0:i1], rr[i0:i1]
        if len(rows_z) <= 2:
            # a heading / a line or two: no column structure to speak of
            runs = [ab for runs in rr_z for ab in runs
                    if ab[1] > near[0] - 2 * char_h and ab[0] < near[1] + 2 * char_h]
            if not runs:
                return None
            cols_z = [{"x0": int(min(a for a, _ in runs)), "x1": int(max(b for _, b in runs)),
                       "fill": 1.0, "peak": 1.0}]
        else:
            cols_z = _columns_from_runs(rr_z, lx0, lx1, char_h)
        _column_char_heights(text, cols_z, rows_z, pitch)
        cols_z = _merge_false_narrow(cols_z, rr_z, char_h, strict=True)
        blk = _select_block(cols_z, char_h, near=near)
        if not blk:
            return None
        blk, st_, en_ = finish_block(blk, rows_z, rr_z)
        return {"i0": i0, "i1": i1, "rows": rows_z, "columns": blk, "starts": st_, "ends": en_}

    def gutters(z):
        c = z["columns"]
        return [(a["x1"] + b["x0"]) / 2 for a, b in zip(c, c[1:])]

    def fits(small, big):
        gs, gb = gutters(small), gutters(big)
        return len(gs) >= 1 and all(any(abs(g - h) <= 1.5 * char_h for h in gb) for g in gs)

    def text_gutters(z):
        # gaps with a column of text on each side (somewhere): the narrow
        # columns at the edge of a calendar - numbers, letters - are crossed
        # by its headings and do not make another layout
        c = z["columns"]
        out = []
        for i in range(len(c) - 1):
            if any(x["kind"] == "text" for x in c[:i + 1]) and any(x["kind"] == "text" for x in c[i + 1:]):
                out.append((c[i]["x1"], c[i + 1]["x0"]))
        return out

    def crossed_share(z, gaps):
        # share of z's lines that write across one of the gaps
        rr_z = rr[z["i0"]:z["i1"]]
        if not gaps or not rr_z:
            return 0.0
        hit = 0
        for runs in rr_z:
            for g0, g1 in gaps:
                # word gaps of a heading in a larger module are no gutter -
                # but bridging them must not bridge the gutter itself
                bridge = min(1.5 * char_h, 0.7 * (g1 - g0))
                sm_runs = []
                for a, b in sorted(runs):
                    if sm_runs and a - sm_runs[-1][1] < bridge:
                        sm_runs[-1][1] = max(sm_runs[-1][1], b)
                    else:
                        sm_runs.append([a, b])
                q0, q1 = g0 + 0.25 * (g1 - g0), g1 - 0.25 * (g1 - g0)
                if any(a <= q0 and b >= q1 for a, b in sm_runs):
                    hit += 1
                    break
        return hit / len(rr_z)

    def compatible(z1, z2):
        # the same structure: neither zone's lines cross the other's gutters
        return crossed_share(z2, text_gutters(z1)) <= 0.2 and crossed_share(z1, text_gutters(z2)) <= 0.2

    zones = [z for z in (make(a, b) for a, b in zone_idx) if z]
    changed = True
    while changed and len(zones) > 1:
        changed = False
        for j in range(len(zones) - 1):
            z1, z2 = zones[j], zones[j + 1]
            small, big = (z1, z2) if len(z1["rows"]) <= len(z2["rows"]) else (z2, z1)
            if compatible(z1, z2) or (len(small["rows"]) <= 3 and fits(small, big)):
                m = make(z1["i0"], z2["i1"])
                if m:
                    zones[j:j + 2] = [m]
                    changed = True
                    break
    for z in zones:
        n_text = sum(1 for c in z["columns"] if c["kind"] == "text")
        z["kind"] = "heading" if len(z["rows"]) <= 2 and n_text <= 1 and len(zones) > 1 else "text"
    return zones


def _text_pauses(wk, rows_w, pitch, x0, x1):
    """Row indices e of rows_w where the text pauses between rows e-1 and e:
    an empty grid row, a faint / heading row on either side, a ruled frame
    line across the block, or just after the first / before the last line
    (a running title, a catchword)."""
    n = len(rows_w)
    out = {1: "edge", n - 1: "edge"} if n >= 2 else {}
    H = wk.hlines.shape[0]
    for e in range(1, n):
        a, b = rows_w[e - 1], rows_w[e]
        if b["k"] - a["k"] >= 2 or a.get("mass", 1) < 0.15 or b.get("mass", 1) < 0.15:
            out[e] = "pause"
            continue
        y0, y1 = int(a["y"] + 0.2 * pitch), int(b["y"] + 0.2 * pitch)
        band = wk.hlines[max(0, y0):min(H, y1), x0:x1]
        if band.size and band.any(axis=0).mean() >= 0.4:
            out[e] = "pause"
    return out


def _segment_zones(row_runs, x0, x1, char_h, min_strength=8.0, M_all=None, breaks=None):
    """Split the rows of a text block into zones with one column structure
    each: [(i0, i1), ...] (row index ranges). A page that changes from one
    column of prose to a table, or from a title line to two columns, gets
    one zone per part; an ordinary page is one zone.

    A zone boundary is where a gutter channel starts or ends *because the
    rows beyond it write straight across it* (not because they are empty).
    ``breaks`` - the row indices e where a boundary may fall (between rows
    e-1 and e): where the text pauses (an empty or heading row, a ruled
    frame line, the first / last line). Inside a paragraph the layout does
    not change - a few word gaps that happen to line up must not cut it."""
    n = len(row_runs)
    if n < 2:
        return [(0, n)]
    M = _row_matrix(row_runs, x0, x1)
    chans = _gutter_channels(M, char_h, min_rows=4, M_all=M_all)
    h = max(1, int(round(0.4 * char_h)))
    allowed = sorted(breaks) if breaks is not None else list(range(1, n))

    # word gaps of a heading in a larger module must not look like a gutter
    kx = max(3, int(1.5 * char_h)) | 1
    Mx = cv2.morphologyEx(M.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((1, kx), np.uint8)) > 0

    def crosses(rows, a, b):
        # one of the rows has ink across (most of) the whole band
        a, b = max(0, a - h), min(M.shape[1], b + h)
        return any(0 <= i < n and Mx[i, a:b].mean() >= 0.5 for i in rows)

    edge_only = set()
    if isinstance(breaks, dict):
        edge_only = {e for e, kind in breaks.items() if kind == "edge"}
    # a channel that only cuts narrow strips off (initials, the first
    # letters of the lines, marks) does not separate columns of text and
    # says nothing about the layout: a column of text on each side, please
    kb = max(3, int(0.5 * char_h)) | 1

    def text_width(cov):
        # widest stretch written by a good share of the rows (small gaps bridged)
        m = cv2.morphologyEx((cov >= 0.3).astype(np.uint8).reshape(1, -1), cv2.MORPH_CLOSE,
                             np.ones((1, kb), np.uint8)).ravel() > 0
        r = _runs(m)
        return max((b_ - a_ for a_, b_ in r), default=0)

    strength = {}
    for c in chans:
        cov = M[c["r0"]:c["r1"]].mean(axis=0)
        if text_width(cov[:c["a"]]) < 4 * char_h or text_width(cov[c["b"]:]) < 4 * char_h:
            continue
        wgt = (c["r1"] - c["r0"]) * min((c["b"] - c["a"] + 2 * h) / char_h, 3.0)
        # the rows just beyond the channel (a heading in a larger module
        # spans two grid rows) must write across it
        for edge, beyond in ((c["r0"], (c["r0"] - 1, c["r0"] - 2)), (c["r1"], (c["r1"], c["r1"] + 1))):
            if edge in (0, n) or not crosses(beyond, c["a"], c["b"]):
                continue
            # a lone first / last line (running title, catchword) is its own
            # zone only against a gutter that runs through the rest of the block
            if edge in edge_only and (c["r1"] - c["r0"]) < 0.8 * (n - 1):
                continue
            near = [e for e in allowed if abs(e - edge) <= 1]
            if near:
                e = min(near, key=lambda e: abs(e - edge))
                strength[e] = strength.get(e, 0.0) + wgt
    cuts = sorted(e for e, s in strength.items() if s >= min_strength)
    # neighbouring cuts (a boundary one row off) are the same boundary
    merged = []
    for e in cuts:
        if merged and e - merged[-1] <= 1:
            if strength[e] > strength[merged[-1]]:
                merged[-1] = e
            continue
        merged.append(e)
    bounds = [0] + merged + [n]
    return [(a, b) for a, b in zip(bounds, bounds[1:]) if b > a]


def _snap_column_edges(block, starts, ends, char_h, nrows):
    """Use the x where many lines start (the vertical ruling the scribe
    aligned to) instead of the cover-profile edge, when there is one."""
    tol = 0.7 * char_h
    for c in block:
        c["x0_aligned"] = False
        best = None
        for s in starts:
            if abs(s["x"] - c["x0"]) <= tol and s["cross"] <= 0.3 * nrows:
                if best is None or s["support"] > best["support"]:
                    best = s
        if best is not None:
            c["x0"] = int(round(best["x"]))
            c["x0_aligned"] = True
        c["x1_aligned"] = False
        best = None
        for e in ends:
            if abs(e["x"] - c["x1"]) <= tol and e["cross"] <= 0.3 * nrows:
                if best is None or e["support"] > best["support"]:
                    best = e
        if best is not None and best["support"] >= 0.4 * nrows:
            c["x1"] = int(round(best["x"]))
            c["x1_aligned"] = True


def _classify_columns(block, char_h):
    widths = [c["x1"] - c["x0"] for c in block]
    wmax = max(widths) if widths else 0
    for c, wd in zip(block, widths):
        c["kind"] = "text" if (wd >= 0.25 * wmax and wd >= 5 * char_h) else "narrow"


def _lines_per_column(block, row_runs, rows_w, rows_blk):
    ks = [r["k"] for r in rows_w]
    for c in block:
        hit = []
        for k, runs in zip(ks, row_runs):
            if any(min(b, c["x1"]) - max(a, c["x0"]) > 0 for a, b in runs):
                hit.append(k)
        c["n_written_rows"] = len(hit)
        c["n_lines"] = (hit[-1] - hit[0] + 1) if hit else 0
        c["first_k"] = hit[0] if hit else None
        c["last_k"] = hit[-1] if hit else None


def _baseline_offsets(text, rows_w, pitch, x0, x1):
    """Mean ink profile of a line -> where its baseline / x-height top sit
    relative to the grid row centre."""
    h = text.shape[0]
    half = int(pitch / 2)
    acc = np.zeros(2 * half + 1)
    n = 0
    for r in rows_w:
        y = int(round(r["y"]))
        if y - half < 0 or y + half + 1 > h:
            continue
        acc += text[y - half:y + half + 1, x0:x1].sum(axis=1)
        n += 1
    if n == 0 or acc.max() <= 0:
        return pitch * 0.2, -pitch * 0.2
    acc = gaussian_filter1d(acc / n, 1.0)
    peak = int(np.argmax(acc))
    thr = 0.35 * acc[peak]
    lo = peak
    while lo > 0 and acc[lo - 1] >= thr:
        lo -= 1
    hi = peak
    while hi < len(acc) - 1 and acc[hi + 1] >= thr:
        hi += 1
    return float(hi - half), float(lo - half)


# ---------------------------------------------------------------------------
# vertical structure, pricking
# ---------------------------------------------------------------------------

def _vertical_structure(block, vlines, char_h):
    """The vertical lines that bound the columns.

    Adjacent columns share one line when they (nearly) touch, and narrow
    columns (calendar numbers, initials) are usually separated by a single
    ruled line too; two text columns always have a line each. A visible ruled
    line close to an edge replaces the edge inferred from the script, and
    visible lines not explained by any column edge (the outer line of a
    double bounding pair, for instance) are kept as well.
    """
    edges = []  # (x, source)
    for i, c in enumerate(block):
        if i == 0:
            edges.append([float(c["x0"]), "text"])
            continue
        p = block[i - 1]
        gap = c["x0"] - p["x1"]
        narrow = "narrow" in (p["kind"], c["kind"])
        if gap < 0.8 * char_h or (narrow and gap < 2.2 * char_h):
            # one line between them - a ruled one inside the gap if visible
            inside = [v for v in vlines if p["x1"] - 0.8 * char_h <= v["x"] <= c["x0"] + 0.8 * char_h]
            if inside:
                v = min(inside, key=lambda v: abs(v["x"] - c["x0"]))
                edges.append([v["x"], "ruled"])
            else:
                edges.append([float(c["x0"]), "text"])
        else:
            edges.append([float(p["x1"]), "text"])
            edges.append([float(c["x0"]), "text"])
    edges.append([float(block[-1]["x1"]), "text"])

    used = set()
    for e in edges:
        if e[1] == "ruled":
            continue
        best, bd = None, 0.8 * char_h
        for j, v in enumerate(vlines):
            d = abs(v["x"] - e[0])
            if d <= bd:
                best, bd = j, d
        if best is not None:
            e[0], e[1] = vlines[best]["x"], "ruled"
            used.add(best)
    for j, v in enumerate(vlines):
        if j not in used and not any(abs(v["x"] - e[0]) < 0.6 * char_h for e in edges):
            edges.append([v["x"], "ruled"])
    edges.sort(key=lambda e: e[0])
    merged = []
    for x, src in edges:
        if merged and x - merged[-1][0] < 0.6 * char_h:
            if src == "ruled":
                merged[-1] = [x, src]
            continue
        merged.append([x, src])
    return [{"x": x, "source": src} for x, src in merged]


def _find_marginalia(wk, text, leaf_box, span, rows_w, rows_all, pitch, leaf_mask=None):
    """Marginal notes: script in the side margins, beside the text block
    (glosses, references, corrections, liturgical cues). Letters close to
    each other are one note. Returns [{"box": (x0, y0, x1, y1), "side",
    "n_lines"}] in work coordinates.

    Not a note: a strip along the leaf edge running down most of the page
    (a ruler lying on the leaf, the edge of the book block)."""
    char_h = wk.char_h
    lx0, ly0, lx1, ly1 = leaf_box
    bx0, bx1 = span[0]["x0"], span[-1]["x1"]
    if not rows_w:
        return []
    y0 = int(max(ly0, rows_w[0]["y"] - 1.0 * pitch))
    y1 = int(min(ly1, rows_w[-1]["y"] + 0.6 * pitch))
    inset = int(0.5 * char_h)
    gap = 0.6 * char_h
    region = np.zeros_like(text)
    region[y0:y1, max(0, lx0 + inset):int(bx0 - gap)] = True
    region[y0:y1, int(bx1 + gap):max(0, lx1 - inset)] = True
    m = text & region
    n, lbl, st, cen = cv2.connectedComponentsWithStats(m.astype(np.uint8))
    if n <= 1:
        return []
    hh = st[1:, cv2.CC_STAT_HEIGHT]
    keep = np.zeros(n, bool)
    keep[1:] = (hh >= 0.4 * char_h) & (hh <= 2.2 * char_h)
    letters = keep[lbl]
    # letters of one note: within ~a word gap across and a line down
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (_odd(1.2 * char_h), _odd(0.8 * pitch)))
    groups = cv2.dilate(letters.astype(np.uint8), k)
    g_n, g_lbl, g_st, _ = cv2.connectedComponentsWithStats(groups)
    block_h = max(1.0, y1 - y0)
    # every ink outside the script: decoration (penwork of an initial) and
    # the tick marks of a ruler
    a_n, a_lbl, a_st, _ = cv2.connectedComponentsWithStats(wk.ink_all.astype(np.uint8))
    a_h, a_w = a_st[:, cv2.CC_STAT_HEIGHT], a_st[:, cv2.CC_STAT_WIDTH]
    # (thick blobs only: a ruled line beside a note is no ornament)
    deco = ((a_h > 2.5 * char_h) | (a_w > 5 * char_h)) & (np.minimum(a_h, a_w) > 0.4 * char_h)
    deco[0] = False
    deco_m = deco[a_lbl]
    tick = (a_h <= max(3, 0.25 * char_h)) & (a_w >= 0.4 * char_h) & (a_w <= 2.5 * char_h)
    tick[0] = False
    tick_m = tick[a_lbl]
    H, W = text.shape
    out = []
    for g in range(1, g_n):
        gx, gy, gw, gh = (int(v) for v in g_st[g, :4])
        sel = (g_lbl[cen[1:, 1].astype(int), cen[1:, 0].astype(int)] == g) & keep[1:]
        if sel.sum() < 2:
            continue
        # script, not stains, a torn edge or the penwork of an initial:
        # letters are open strokes (a spot fills its box), of one module
        # (similar heights, not tiny specks) and not thin vertical streaks
        hs_, ws_ = st[1:, 3][sel].astype(float), st[1:, 2][sel].astype(float)
        fill = st[1:, cv2.CC_STAT_AREA][sel] / np.maximum(1, ws_ * hs_)
        if (float(np.median(fill)) > 0.72 or float(np.median(hs_)) < 0.5 * char_h
                or float(np.std(hs_) / np.mean(hs_)) > 0.5 or float(np.median(ws_ / hs_)) < 0.45):
            continue
        cx = cen[1:, 0][sel]
        cy = cen[1:, 1][sel]
        ax0, ax1 = int(st[1:, 0][sel].min()), int((st[1:, 0] + st[1:, 2])[sel].max())
        ay0, ay1 = int(st[1:, 1][sel].min()), int((st[1:, 1] + st[1:, 3])[sel].max())
        if ax1 - ax0 < 1.0 * char_h:
            continue
        at_edge = ax0 <= lx0 + 1.5 * char_h or ax1 >= lx1 - 1.5 * char_h
        if at_edge and (ay1 - ay0) > 0.6 * block_h:
            continue
        # on a real leaf edge (not the border of the image): the facing page
        # of an opening, an object lying on the leaf
        if (lx0 > 2 and ax0 <= lx0 + 0.25 * char_h) or (lx1 < W - 2 and ax1 >= lx1 - 0.25 * char_h):
            continue
        e = int(char_h)
        ex0, ey0, ex1, ey1 = max(0, ax0 - e), max(0, ay0 - e), min(W, ax1 + e), min(H, ay1 + e)
        ink_here = wk.ink_all[ey0:ey1, ex0:ex1].sum()
        # penwork / a border: the "letters" are loose bits of a large ornament
        if ink_here and deco_m[ey0:ey1, ex0:ex1].sum() > 0.3 * ink_here:
            continue
        # written on the parchment: a ruler or an object lying on the leaf
        # has another colour around its "letters"
        if leaf_mask is not None:
            bg = ~wk.ink_all[ey0:ey1, ex0:ex1]
            if bg.sum() and (leaf_mask[ey0:ey1, ex0:ex1] & bg).sum() < 0.5 * bg.sum():
                continue
        # the scale of a ruler: digits among short horizontal ticks that
        # start (or end) at one edge - abbreviation strokes of the script are
        # short horizontals too, but scattered
        r3 = int(3 * char_h)
        t_n, _, t_st, _ = cv2.connectedComponentsWithStats(
            tick_m[max(0, ay0 - r3):min(H, ay1 + r3), max(0, ax0 - r3):min(W, ax1 + r3)].astype(np.uint8))
        if t_n - 1 >= 4:
            tol = max(2, int(0.15 * char_h))
            best = 0
            for edge_x in (t_st[1:, 0], t_st[1:, 0] + t_st[1:, 2]):
                for x in edge_x:
                    best = max(best, int((np.abs(edge_x - x) <= tol).sum()))
            if best >= 4:
                continue
        # the note's own lines (glosses are often written smaller and closer
        # than the text): letter centres more than ~half a letter apart
        ys = np.sort(cy)
        n_lines = 1 + int((np.diff(ys) > 0.6 * float(np.median(hs_))).sum())
        side = "left" if float(np.mean(cx)) < bx0 else "right"
        out.append({"box": (ax0, ay0, ax1, ay1), "side": side, "n_lines": n_lines})
    out.sort(key=lambda d: (d["side"] != "left", d["box"][1]))
    return out


def _detect_pricking(wk, leaf_box, block, ruled_y, pitch):
    """Pricks for the horizontal ruling: a column of small holes / dots in a
    margin, one per ruled line. Looked for in both side margins (whether the
    outer margin is left or right depends on recto/verso)."""
    char_h = wk.char_h
    lx0, ly0, lx1, ly1 = leaf_box
    bx0, bx1 = block[0]["x0"], block[-1]["x1"]
    ys = np.array(sorted(ruled_y.values())) if ruled_y else np.zeros(0)
    if len(ys) < 5:
        return {"detected": None, "points": []}
    y0, y1 = int(max(0, ys[0] - pitch)), int(min(wk.L.shape[0], ys[-1] + pitch))
    dev = np.abs(wk.diff)
    best = {"detected": None, "points": []}
    # pricks sit a few mm inside the edge; the edge itself (its shadow, its
    # nicks) is far too noisy to tell a trimmed prick from damage
    for xa, xb in ((int(lx0 + 0.5 * char_h), int(bx0 - 1.0 * char_h)),
                   (int(bx1 + 1.0 * char_h), int(lx1 - 0.5 * char_h))):
        xa, xb = max(0, xa), min(wk.L.shape[1], xb)
        if xb - xa < 3:
            continue
        sub = (dev[y0:y1, xa:xb] > 30).astype(np.uint8)
        n, lbl, st, cen = cv2.connectedComponentsWithStats(sub)
        pts = []
        for i in range(1, n):
            ww, hh, ar = st[i, cv2.CC_STAT_WIDTH], st[i, cv2.CC_STAT_HEIGHT], st[i, cv2.CC_STAT_AREA]
            if not (2 <= ar <= 0.6 * char_h * char_h):
                continue
            if ww > 0.9 * char_h or hh > 0.9 * char_h or max(ww, hh) > 3 * min(ww, hh):
                continue
            pts.append((float(cen[i, 0] + xa), float(cen[i, 1] + y0)))
        if len(pts) < 5:
            continue
        pts = np.array(pts)
        # the pricks of one column share x
        hist = np.bincount(np.clip((pts[:, 0] - xa).astype(int), 0, None))
        sm = gaussian_filter1d(hist.astype(float), max(1.0, 0.3 * char_h))
        cx = xa + int(np.argmax(sm))
        col = pts[np.abs(pts[:, 0] - cx) <= 0.6 * char_h]
        if len(col) < 5:
            continue
        res = np.array([np.min(np.abs(ys - y)) for y in col[:, 1]])
        on = col[res <= 0.2 * pitch]
        if len(on) >= max(5, 0.35 * len(ys)) and len(on) >= 0.6 * len(col):
            if len(on) > len(best["points"]):
                best = {"detected": True, "points": on.tolist()}
    return best


# ---------------------------------------------------------------------------
# result in original-image coordinates
# ---------------------------------------------------------------------------

def _finalize(res, wk, ow, oh, px_per_mm, name):
    out = {
        "version": ALGORITHM_VERSION,
        "name": name,
        "image": {"width": ow, "height": oh},
        "skew_deg": round(-wk.skew_deg, 2),
        "px_per_mm": px_per_mm,
        "warnings": list(wk.warnings),
    }
    if res.get("empty"):
        out["empty"] = True
        return out
    s = wk.scale
    Mi = wk.rot_inv

    def pt(x, y):
        """deskewed work coords -> original image px"""
        X = Mi[0, 0] * x + Mi[0, 1] * y + Mi[0, 2]
        Y = Mi[1, 0] * x + Mi[1, 1] * y + Mi[1, 2]
        return [round(X / s, 1), round(Y / s, 1)]

    def seg(x0, y0, x1, y1):
        return [pt(x0, y0), pt(x1, y1)]

    def box(x0, y0, x1, y1):
        return [pt(x0, y0), pt(x1, y0), pt(x1, y1), pt(x0, y1)]

    def L(v):  # work length -> original px
        return round(float(v) / s, 1)

    char_h = wk.char_h
    pitch = res["pitch"]
    R = res["ruling"]
    lx0, ly0, lx1, ly1 = res["leaf"]
    block = res["columns"]
    base_off = R["baseline_offset"]
    rows_all = {r["k"]: r for r in res["rows_all"]}
    written_ks = {r["k"] for r in res["rows_w"]}

    def line_y(k):
        if k in R["ruled_y"] and (R["grid_visible"]):
            return R["ruled_y"][k]
        if k in rows_all:
            return rows_all[k]["y"] + base_off
        return rows_all[min(rows_all)]["y"] + base_off + (k - min(rows_all)) * pitch

    vrules = res["vrules"]
    k_top, k_bot = R["k_top"], R["k_bot"]
    wy0, wy1 = line_y(k_top), line_y(k_bot)
    if R["written_above_top_line"] is None and k_top == R["k_first"]:
        # invisible ruling: the first baseline stands in for the top line
        wy0 = line_y(R["k_first"])

    # zones: (kind, columns, vertical rules, first k, last k, y from, y to)
    zraw = res.get("zones") or []
    if zraw:
        zrec = []
        for i, z in enumerate(zraw):
            kf, kl = z["rows"][0]["k"], z["rows"][-1]["k"]
            if i == 0:
                kf = min(kf, k_top)
            if i == len(zraw) - 1:
                kl = max(kl, k_bot)
            ya = wy0 if i == 0 else line_y(kf) - 0.75 * pitch
            yb = wy1 if i == len(zraw) - 1 else line_y(kl) + 0.1 * pitch
            zrec.append({"kind": z["kind"], "cols": z["columns"], "vrules": z["vrules"],
                         "k0": kf, "k1": kl, "ya": ya, "yb": yb, "main": z["columns"] is block})
    else:
        zrec = [{"kind": "text", "cols": block, "vrules": vrules, "k0": k_top, "k1": k_bot,
                 "ya": wy0, "yb": wy1, "main": True}]
    all_vx = [v["x"] for z in zrec for v in z["vrules"]]
    wx0 = min(all_vx) if all_vx else min(z["cols"][0]["x0"] for z in zrec)
    wx1 = max(all_vx) if all_vx else max(z["cols"][-1]["x1"] for z in zrec)

    # horizontal ruled lines / baselines
    hr_by_k = {h["k"]: h for h in R["hrules"]}
    lines = []
    for k in range(k_top, k_bot + 1):
        y = line_y(k)
        h = hr_by_k.get(k)
        x0, x1 = (h["x0"], h["x1"]) if h else (wx0, wx1)
        lines.append({
            "k": k - k_top,
            "points": seg(x0, y, x1, y),
            "written": k in written_ks,
            "ruled": bool(h) and h["continuity"] >= 0.25,
            "through": bool(h and h["through"]),
        })
    through = [l for l in lines if l["through"]]

    single = len(zrec) == 1
    zones_out, vr, cols = [], [], []
    for zi, z in enumerate(zrec):
        zvr = []
        for v in z["vrules"]:
            det = next((d for d in R["vlines"] if abs(d["x"] - v["x"]) < 1), None)
            y_a, y_b = z["ya"], z["yb"]
            if det and single:
                y_a, y_b = min(y_a, det["y0"]), max(y_b, det["y1"])
            zvr.append({"x_px": L(v["x"] - lx0), "points": seg(v["x"], y_a, v["x"], y_b),
                        "source": v["source"], "zone": zi})
        ztop = z["ya"] - (0.7 * pitch if zi == 0 else 0.0)
        zcols = [{
            "kind": c["kind"],
            "width_px": L(c["x1"] - c["x0"]),
            "n_lines": int(c["n_lines"]),
            "polygon": box(c["x0"], ztop, c["x1"], z["yb"]),
            "zone": zi,
        } for c in z["cols"]]
        zx = sorted(v["x"] for v in z["vrules"])
        zx0 = zx[0] if zx else z["cols"][0]["x0"]
        zx1 = zx[-1] if zx else z["cols"][-1]["x1"]
        zones_out.append({
            "kind": z["kind"],
            "n_lines": int(z["k1"] - z["k0"] + 1),
            "first_line": int(z["k0"] - k_top),
            "n_text_columns": sum(1 for c in zcols if c["kind"] == "text"),
            "n_columns_total": len(zcols),
            "columns": zcols,
            "vertical_rules": zvr,
            "distances_px": {"vertical": [L(b - a) for a, b in zip(zx, zx[1:])]},
            "polygon": box(zx0, ztop, zx1, z["yb"]),
            "width_px": L(zx1 - zx0),
            "height_px": L(z["yb"] - z["ya"]),
            "main": bool(z["main"]),
        })
        vr += zvr
        if z["main"]:
            cols = zcols
    text_cols = [c for c in cols if c["kind"] == "text"]

    hy = sorted({line_y(k_top), line_y(k_bot)} | {line_y(l["k"] + k_top) for l in through})
    dist_h = [L(b - a) for a, b in zip(hy, hy[1:])]
    dist_v = next(z["distances_px"]["vertical"] for z in zones_out if z["main"])

    above = R["written_above_top_line"]
    n_lines = int(R["n_lines"])
    pr = res["pricking"]

    out.update({
        "page": {"polygon": box(lx0, ly0, lx1, ly1), "width_px": L(lx1 - lx0), "height_px": L(ly1 - ly0)},
        "written_space": {"polygon": box(wx0, wy0, wx1, wy1), "width_px": L(wx1 - wx0), "height_px": L(wy1 - wy0)},
        "margins_px": {"top": L(wy0 - ly0), "bottom": L(ly1 - wy1), "left": L(wx0 - lx0), "right": L(lx1 - wx1)},
        "line_pitch_px": L(pitch),
        "x_height_px": L(base_off - res["xheight_top_offset"]),
        "lines_per_page": n_lines,
        "lines_written": len(written_ks),
        "n_text_columns": len(text_cols),
        "n_columns_total": len(cols),
        "columns": cols,
        "zones": zones_out,
        "lines": lines,
        "vertical_rules": vr,
        "distances_px": {"vertical": dist_v, "horizontal": dist_h},
        "ruling": {
            "horizontal_visible": bool(R["grid_visible"]),
            "vertical_visible": sum(1 for v in vr if v["source"] == "ruled"),
            "method": R["method"],
            "color": R["color"],
            "through_lines": len(through),
        },
        "written_above_top_line": above,
        "pricking": {"detected": pr["detected"], "points": [pt(x, y) for x, y in pr["points"]]},
        "marginalia": {
            "count": len(res.get("marginalia") or []),
            "left": sum(1 for m in res.get("marginalia") or [] if m["side"] == "left"),
            "right": sum(1 for m in res.get("marginalia") or [] if m["side"] == "right"),
            "lines": sum(m["n_lines"] for m in res.get("marginalia") or []),
            "items": [{"side": m["side"], "n_lines": int(m["n_lines"]), "polygon": box(*m["box"])}
                      for m in res.get("marginalia") or []],
        },
    })
    if px_per_mm:
        out["mm"] = _to_mm(out, px_per_mm)
    return out


def _to_mm(out, ppm):
    f = lambda v: round(v / ppm, 1)  # noqa: E731
    return {
        "page": {"width": f(out["page"]["width_px"]), "height": f(out["page"]["height_px"])},
        "written_space": {"width": f(out["written_space"]["width_px"]), "height": f(out["written_space"]["height_px"])},
        "margins": {k: f(v) for k, v in out["margins_px"].items()},
        "line_pitch": f(out["line_pitch_px"]),
        "columns": [f(c["width_px"]) for c in out["columns"]],
        "distances": {"vertical": [f(v) for v in out["distances_px"]["vertical"]],
                      "horizontal": [f(v) for v in out["distances_px"]["horizontal"]]},
        "zones": [{"width": f(z["width_px"]), "height": f(z["height_px"]),
                   "columns": [f(c["width_px"]) for c in z["columns"]],
                   "vertical": [f(v) for v in z["distances_px"]["vertical"]]}
                  for z in out.get("zones", [])],
    }


def _jsonable(o):
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return o
