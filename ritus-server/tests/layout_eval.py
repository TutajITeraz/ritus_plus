"""Evaluate layout_analysis against the hand-made references in
tests/layout_tests (Data_*.png / Layout-*.png).

The test images carry no physical scale, so lengths are compared as
proportions (written-space height / width, horizontal ruling distances
relative to the written-space height); counts are compared directly.

    python tests/layout_eval.py            # table
    python tests/layout_eval.py --draw DIR # also write overlays to DIR
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import layout_analysis as la  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "layout_tests")

# From Data_landense.png / Data_WRu_I_F_366.png and the Layout-* diagrams.
# lines: lines per page; acc: also accepted (a page may write fewer lines
# than its quire is ruled for); vlines: vertical ruled lines in the diagram.
LANDENSE_A = dict(lines=33, text_cols=1, vlines=6, above=True, ws=(169, 136), method=None)
LANDENSE_B = dict(lines=16, text_cols=1, vlines=4, above=True, ws=(154, 102), method=None)
LANDENSE_C = dict(lines=16, text_cols=2, vlines=7, above=True, ws=(163, 120), method=None)
WRU_A = dict(lines=24, text_cols=1, vlines=2, above=False, ws=(253, 177), method="ink",
             hdist=(21, 209, 21), pricking=True)

CASES = {
    "test_landense_layout_a.png": LANDENSE_A,
    "test_landense_layout_a2.png": dict(LANDENSE_A, acc=(32,)),  # April: 2 + 30 lines written
    "test_landense_layout_b.png": dict(LANDENSE_B, marg=(0, 0)),
    "test_landense_layout_b_2.png": dict(LANDENSE_B, acc=(15,), marg=(2, 0)),  # first line erased
    "test_landense_layout_c.png": LANDENSE_C,
    "test_landense_layout_c2.png": LANDENSE_C,
    "test_PL-WRu_I_F_366_layout_a.png": dict(WRU_A, marg=(0, 0)),
    "test_PL-WRu_I_F_366_layout_a2.png": WRU_A,
    "test_PL-WRu_I_F_366_layout_a3.png": WRU_A,
    # Pages added later (project "Test analysis"), checked by hand:
    # zones = [(text columns, lines), ...] from top to bottom.
    # A printed missal: two columns under a running title, no ruling.
    "test_real.png": dict(lines=42, acc=(41,), text_cols=2, method_none=True, marg=(8, 1)),
    # Synthetic: title / 2 columns x 7 / sub-title / 2 columns x 10.
    "test_img.png": dict(text_cols=2, zones=[(1, 2), (2, 7), (1, 2), (2, 10)], leaf_full=True, marg=(4, 0)),
    "test_img3.png": dict(text_cols=2, zones=[(1, 1), (2, 7), (1, 2), (2, 10)], leaf_full=True, marg=(4, 0)),
    # A sacramentary, one column (crops of the page, no leaf edges).
    "test_red1.jpg": dict(lines=18, text_cols=1, zones=1, marg=(1, 0)),
    "test_red2.jpg": dict(lines=13, acc=(14,), text_cols=1, zones=1),
    # Computus page: prose, a ruled table, prose.
    "image_with_ruller2.jpg": dict(zone_cols=[1, 3, 1], first_zone_lines=14),
    # An opening photographed on a table: the right page, one column.
    "image_with_ruller.jpeg": dict(lines=33, acc=(32, 34), text_cols=1, zones=1),
}


def draw(img, r):
    vis = img.copy()
    t = max(1, int(round(max(img.shape[:2]) / 900)))

    def poly(p, col, th=t):
        cv2.polylines(vis, [np.array(p, np.int32)], True, col, th)

    poly(r["page"]["polygon"], (0, 255, 255), 2 * t)
    poly(r["written_space"]["polygon"], (0, 160, 0), t)
    zones = r.get("zones") or [{"columns": r["columns"]}]
    for z in zones:
        if len(zones) > 1:
            poly(z["polygon"], (0, 200, 0), 2 * t)
        for c in z["columns"]:
            poly(c["polygon"], (255, 0, 0) if c["kind"] == "text" else (255, 0, 255), t)
    for ln in r["lines"]:
        a, b = ln["points"]
        col = (0, 0, 255) if ln["through"] else ((0, 140, 255) if ln["written"] else (0, 200, 200))
        cv2.line(vis, tuple(map(int, a)), tuple(map(int, b)), col, t)
    for v in r["vertical_rules"]:
        a, b = v["points"]
        cv2.line(vis, tuple(map(int, a)), tuple(map(int, b)), (0, 0, 255) if v["source"] == "ruled" else (255, 120, 0), t)
    for m in (r.get("marginalia") or {}).get("items", []):
        poly(m["polygon"], (255, 0, 255), 2 * t)
    for x, y in r["pricking"]["points"]:
        cv2.circle(vis, (int(x), int(y)), 4 * t, (255, 0, 255), t)
    return vis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draw")
    a = ap.parse_args()
    ok_total = 0
    checks_total = 0
    rows = []
    for fn, exp in CASES.items():
        path = os.path.join(HERE, fn)
        r = la.analyze_layout(path, name=fn)
        if a.draw:
            os.makedirs(a.draw, exist_ok=True)
            cv2.imwrite(os.path.join(a.draw, "eval_" + fn), draw(la.load_image(path), r))
        checks = []
        if "lines" in exp:
            lines_ok = r["lines_per_page"] == exp["lines"] or r["lines_per_page"] in exp.get("acc", ())
            checks.append(("lines", r["lines_per_page"], exp["lines"], lines_ok))
        if "text_cols" in exp:
            checks.append(("text cols", r["n_text_columns"], exp["text_cols"], r["n_text_columns"] == exp["text_cols"]))
        if "vlines" in exp:
            nv = len(r["vertical_rules"])
            checks.append(("vlines", nv, exp["vlines"], abs(nv - exp["vlines"]) <= 1))
        if "above" in exp:
            ab = r["written_above_top_line"]
            checks.append(("above", ab, exp["above"], ab is None or ab == exp["above"]))
        if "ws" in exp:
            ws = r["written_space"]
            ratio = ws["height_px"] / max(1, ws["width_px"])
            eratio = exp["ws"][0] / exp["ws"][1]
            checks.append(("ws h/w", round(ratio, 2), round(eratio, 2), abs(ratio / eratio - 1) <= 0.12))
        zs = r.get("zones") or []
        if isinstance(exp.get("zones"), int):
            checks.append(("zones", len(zs), exp["zones"], len(zs) == exp["zones"]))
        elif "zones" in exp:
            got = [(z["n_text_columns"], z["n_lines"]) for z in zs]
            want = exp["zones"]
            good = len(got) == len(want) and all(g[0] == w[0] and abs(g[1] - w[1]) <= 1 for g, w in zip(got, want))
            checks.append(("zones", got, want, good))
        if "zone_cols" in exp:
            got = [z["n_text_columns"] for z in zs]
            checks.append(("zone cols", got, exp["zone_cols"], got == exp["zone_cols"]))
        if "first_zone_lines" in exp:
            got = zs[0]["n_lines"] if zs else None
            checks.append(("zone1 lines", got, exp["first_zone_lines"], got is not None and abs(got - exp["first_zone_lines"]) <= 1))
        if "marg" in exp:
            # marginal notes: (expected count, tolerance)
            got = (r.get("marginalia") or {}).get("count", 0)
            want, tol = exp["marg"]
            checks.append(("marginalia", got, want, abs(got - want) <= tol))
        if exp.get("method_none"):
            checks.append(("method", r["ruling"]["method"], None, r["ruling"]["method"] is None))
        if exp.get("leaf_full"):
            fw = r["page"]["width_px"] / r["image"]["width"]
            checks.append(("leaf w", round(fw, 2), 1.0, fw >= 0.95))
        if exp.get("method"):
            checks.append(("method", r["ruling"]["method"], exp["method"], r["ruling"]["method"] == exp["method"]))
        if exp.get("hdist"):
            hd = r["distances_px"]["horizontal"]
            eh = exp["hdist"]
            got = [round(v / sum(hd), 3) for v in hd] if hd else []
            want = [round(v / sum(eh), 3) for v in eh]
            good = len(got) == len(want) and all(abs(g - w) <= 0.02 for g, w in zip(got, want))
            checks.append(("hdist", got, want, good))
        if "pricking" in exp:
            checks.append(("pricking", r["pricking"]["detected"], exp["pricking"], r["pricking"]["detected"] == exp["pricking"]))
        n_ok = sum(c[3] for c in checks)
        ok_total += n_ok
        checks_total += len(checks)
        rows.append((fn, checks, r))
    for fn, checks, r in rows:
        print(fn)
        for name, got, want, ok in checks:
            print(f"   {'OK ' if ok else 'XX '} {name:10s} got={got!s:24s} want={want}")
        print(f"       ncols={r['n_columns_total']} vdist={r['distances_px']['vertical']} hdist={r['distances_px']['horizontal']} "
              f"pitch={r['line_pitch_px']} method={r['ruling']['method']}/{r['ruling']['color']} margins={r['margins_px']}")
    print(f"\nSCORE {ok_total}/{checks_total}")


if __name__ == "__main__":
    main()
