"""Layout of a whole manuscript: group the analysed pages into layout types
(A, B, C, ...) and describe each type in one table row, as a codicologist
does (see tests/layout_tests/Data_landense.png):

    name | where in MS | how many columns | lines per page | written space
    max. | ruling method | distance between horizontal ruling | distance
    between vertical ruling | written above the top line | pricking | comments

Only the grouping is stored (which page belongs to which type, the
representative page of each type). Everything measured is read from the
pages' own analyses and converted to mm with the scale each page has *now*,
so a scale measured after the analysis (photogrammetry) shows up at once and
the steps can be done in any order.
"""

from __future__ import annotations

import csv
import io
import re
import statistics
import zipfile
from collections import Counter

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

CSV_COLUMNS = [
    ("name", "name"),
    ("where", "where in MS"),
    ("columns", "how many columns"),
    ("lines", "lines per page"),
    ("written", "written space max."),
    ("method", "ruling method"),
    ("hRuling", "distance between horizontal ruling"),
    ("vRuling", "distance between vertical ruling"),
    ("above", "written above the top line"),
    ("pricking", "pricking"),
    ("comments", "comments"),
]


def _letter(i):
    return LETTERS[i] if i < len(LETTERS) else f"Z{i - len(LETTERS) + 2}"


# ---------------------------------------------------------------------------
# grouping
# ---------------------------------------------------------------------------

def page_features(layout):
    """What makes two pages "the same layout". None for a page without text."""
    if not layout or layout.get("empty") or "written_space" not in layout:
        return None
    zones = layout.get("zones") or []
    text_zones = [z for z in zones if z.get("kind") != "heading"] or zones
    if len(text_zones) > 1:
        sig = tuple(z["n_text_columns"] for z in text_zones)
    else:
        sig = (layout["n_text_columns"],)
    ws = layout["written_space"]
    page = layout["page"]
    return {
        "sig": sig,
        "lines": int(layout["lines_per_page"]),
        "ratio": ws["height_px"] / max(1.0, ws["width_px"]),
        # the width of the written space in line pitches: independent of the
        # photograph's resolution and of a missing (erased, unwritten) line
        "width_p": ws["width_px"] / max(1.0, layout.get("line_pitch_px") or 1.0),
        "ws_rel": (ws["width_px"] / max(1.0, page["width_px"]), ws["height_px"] / max(1.0, page["height_px"])),
        "through": int(layout["ruling"].get("through_lines") or 0) > 0,
    }


def _fits(f, g):
    if f["sig"] != g["sig"]:
        return False
    lines = g["lines"]
    if abs(f["lines"] - lines) > max(2, round(0.1 * lines)):
        return False
    if abs(f["width_p"] / g["width_p"] - 1) > 0.2:
        return False
    return True


def group_pages(pages):
    """pages: [{"image_id", "name", "layout"}] in manuscript order.

    Returns {"groups": [{"letter", "image_ids", "representative"}],
             "runs": [{"letter", "image_ids"}], "assign": {image_id: letter},
             "skipped": [image_id, ...]} - JSON-able, ids only."""
    groups = []          # {"feat": running medians, "members": [(id, feat)]}
    assign, skipped = {}, []
    for p in pages:
        f = page_features(p.get("layout"))
        if f is None:
            skipped.append(p["image_id"])
            continue
        for gi, g in enumerate(groups):
            if _fits(f, g["feat"]):
                g["members"].append((p["image_id"], f))
                fs = [m[1] for m in g["members"]]
                g["feat"] = {"sig": f["sig"],
                             "lines": int(round(statistics.median(x["lines"] for x in fs))),
                             "ratio": statistics.median(x["ratio"] for x in fs),
                             "width_p": statistics.median(x["width_p"] for x in fs)}
                assign[p["image_id"]] = gi
                break
        else:
            groups.append({"feat": dict(f), "members": [(p["image_id"], f)]})
            assign[p["image_id"]] = len(groups) - 1
    out_groups = []
    for gi, g in enumerate(groups):
        fs = g["members"]
        med_lines = statistics.median(m[1]["lines"] for m in fs)
        med_ratio = statistics.median(m[1]["ratio"] for m in fs)
        rep = min(fs, key=lambda m: (abs(m[1]["lines"] - med_lines), abs(m[1]["ratio"] - med_ratio)))[0]
        out_groups.append({"letter": _letter(gi), "image_ids": [m[0] for m in fs], "representative": rep})
    letter_of = {iid: _letter(gi) for iid, gi in assign.items()}
    runs = []
    for p in pages:
        iid = p["image_id"]
        if iid not in letter_of:
            continue   # a blank page neither starts nor ends a run
        if runs and runs[-1]["letter"] == letter_of[iid]:
            runs[-1]["image_ids"].append(iid)
        else:
            runs.append({"letter": letter_of[iid], "image_ids": [iid]})
    return {"groups": out_groups, "runs": runs, "assign": letter_of, "skipped": skipped}


# ---------------------------------------------------------------------------
# table rows (computed on read, with the current scales)
# ---------------------------------------------------------------------------

def _num(v):
    return f"{v:.0f}"


def _len(px, ppm):
    return (_num(px / ppm), "mm") if ppm else (_num(px), "px")


def _list(values, ppm):
    if not values:
        return "–"
    unit = "mm" if ppm else "px"
    return "/".join(_num(v / ppm if ppm else v) for v in values) + f" {unit}"


def describe_group(pages_by_id, group):
    """One table row for a layout type. pages_by_id: {image_id: {"name",
    "layout", "ppm"}}; ``ppm`` is the page's current scale (px per mm)."""
    members = [pages_by_id[i] for i in group["image_ids"] if i in pages_by_id]
    rep = pages_by_id.get(group["representative"]) or members[0]
    L = rep["layout"]
    ppm = rep.get("ppm")
    lines = [m["layout"]["lines_per_page"] for m in members]
    counts = Counter(lines)
    top = max(counts.values())
    mode = max(v for v, n in counts.items() if n == top)   # a tie: the ruled count
    lines_s = str(mode) if min(lines) == max(lines) else f"{mode} ({min(lines)}–{max(lines)})"

    # written space max.: in mm over the pages whose scale is known, else
    # in px of the representative page
    scaled = [m for m in members if m.get("ppm")]
    if scaled:
        h = max(m["layout"]["written_space"]["height_px"] / m["ppm"] for m in scaled)
        w = max(m["layout"]["written_space"]["width_px"] / m["ppm"] for m in scaled)
        written = f"{_num(h)} mm x {_num(w)} mm"
    else:
        ws = L["written_space"]
        written = f"{_num(ws['height_px'])} px x {_num(ws['width_px'])} px"

    zones = [z for z in (L.get("zones") or []) if z.get("kind") != "heading"]
    if len(zones) > 1:
        columns = " / ".join(str(z["n_text_columns"]) for z in zones)
    else:
        columns = str(L["n_text_columns"])

    methods = Counter((m["layout"]["ruling"].get("method"), m["layout"]["ruling"].get("color")) for m in members)
    (method, color), _ = methods.most_common(1)[0]
    method_s = "–"
    if method:
        method_s = {"ink": "ink", "plummet": "plummet (lead point)"}.get(method, method)
        if color == "red":
            method_s += " (red)"

    hdist = L["distances_px"]["horizontal"] if L["ruling"].get("through_lines") else []
    text_cols = [c["width_px"] for c in L["columns"] if c["kind"] == "text"]
    vdist = L["distances_px"]["vertical"]
    v_ruling = _list(text_cols, ppm).rsplit(" ", 1)[0] if (text_cols and len(L["vertical_rules"]) >= 2) else "–"

    above_vals = [m["layout"].get("written_above_top_line") for m in members]
    above_vals = [a for a in above_vals if a is not None]
    above = "?" if not above_vals else ("Yes" if Counter(above_vals).most_common(1)[0][0] else "No")
    pricking = "yes" if any((m["layout"].get("pricking") or {}).get("detected") for m in members) else "–"

    notes = [(m["layout"].get("marginalia") or {}) for m in members]
    n_notes = sum(x.get("count", 0) for x in notes)
    pages_with = sum(1 for x in notes if x.get("count"))
    if n_notes:
        left = sum(x.get("left", 0) for x in notes)
        right = sum(x.get("right", 0) for x in notes)
        marginalia = f"{n_notes} on {pages_with} of {len(members)} page(s) (left {left}, right {right})"
    else:
        marginalia = "–"

    comments = []
    if len(vdist) > 1:
        comments.append(f"Distance between all the vertical lines: {_list(vdist, ppm)}.")
    if len(zones) > 1:
        comments.append(f"Mixed layout in {len(zones)} parts ({columns} text columns, top to bottom).")
    if n_notes:
        comments.append(f"Marginal notes: {marginalia}.")
    if not ppm:
        comments.append("No scale: lengths in px.")
    return {
        "name": group["letter"],
        "columns": columns,
        "lines": lines_s,
        "written": written,
        "method": method_s,
        "hRuling": _list(hdist, ppm) if len(hdist) > 1 else "–",
        "vRuling": v_ruling,
        "above": above,
        "pricking": pricking,
        "comments": " ".join(comments),
        "marginalia": marginalia,
        "pages": len(members),
        "representative": rep.get("image_id"),
    }


def summary_rows(grouping, pages_by_id):
    """Rows as in Data_landense.png: one per run of consecutive pages of a
    layout type (a type that comes back later gets another row), with the
    values of the whole type."""
    by_letter = {g["letter"]: describe_group(pages_by_id, g) for g in grouping["groups"]}
    rows = []
    for run in grouping["runs"]:
        ids = [i for i in run["image_ids"] if i in pages_by_id]
        if not ids:
            continue
        first, last = pages_by_id[ids[0]]["name"], pages_by_id[ids[-1]]["name"]
        row = dict(by_letter[run["letter"]])
        row["where"] = first if first == last else f"{first} - {last}"
        row["run_pages"] = len(ids)
        row["image_ids"] = ids
        rows.append(row)
    return rows, by_letter


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def safe_name(name):
    s = re.sub(r"[\\/:*?\"<>|\s]+", "_", (name or "manuscript").strip())
    return s.strip("._") or "manuscript"


def schematic_filename(manuscript, letter, ext="png"):
    """Layout-A_landense.png - the naming of the hand-made diagrams."""
    return f"Layout-{letter}_{safe_name(manuscript)}.{ext}"


def rows_to_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for _, h in CSV_COLUMNS] + ["pages", "marginal notes"])
    for r in rows:
        w.writerow([r.get(k, "") for k, _ in CSV_COLUMNS] + [r.get("run_pages", r.get("pages", "")), r.get("marginalia", "")])
    return buf.getvalue()


def build_zip(manuscript, rows, schematics):
    """schematics: {letter: png bytes}. CSV (UTF-8 with BOM, for Excel) and
    one diagram per layout type."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"Layout_{safe_name(manuscript)}.csv", "﻿" + rows_to_csv(rows))
        for letter, png in sorted(schematics.items()):
            if png:
                z.writestr(schematic_filename(manuscript, letter), png)
    return out.getvalue()
