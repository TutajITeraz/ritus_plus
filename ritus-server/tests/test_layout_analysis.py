"""
TITLE: test_layout_analysis.py
DESCRIPTION: Codicological layout analysis (layout_analysis.py) and its API.

  The algorithm is checked against the hand-made references in
  tests/layout_tests (Data_*.png, Layout-*.png): lines per page, number of
  text columns, written above / below the top line, ruling method and the
  proportions of the through-ruled horizontals (21/209/21 mm in
  PL-WRu I F 366). The test images carry no physical scale, so lengths are
  compared as proportions.

  The API part imports the server in a sandbox (see test_job_auto_resume.py)
  so that nothing touches the developer's own database.
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import pytest  # noqa: E402

import layout_analysis as la  # noqa: E402

IMG = os.path.join(HERE, "layout_tests")


def run(name, **kw):
    return la.analyze_layout(os.path.join(IMG, name), **kw)


@pytest.mark.parametrize("name,lines,cols", [
    ("test_PL-WRu_I_F_366_layout_a.png", 24, 1),
    ("test_PL-WRu_I_F_366_layout_a2.png", 24, 1),
    ("test_PL-WRu_I_F_366_layout_a3.png", 24, 1),
    ("test_landense_layout_a.png", 33, 1),
    ("test_landense_layout_a2.png", 32, 1),    # April: 2 + 30 lines written
    ("test_landense_layout_b.png", 16, 1),
    ("test_landense_layout_c.png", 16, 2),
    ("test_landense_layout_c2.png", 16, 2),
])
def test_lines_and_columns(name, lines, cols):
    r = run(name)
    assert r["lines_per_page"] == lines
    assert r["n_text_columns"] == cols


def test_calendar_has_margin_columns():
    # Layout A of the Landense calendar: 1 text column + 4 narrow columns
    # (golden numbers, dominical letters, ...) = 6 vertical lines.
    r = run("test_landense_layout_a.png")
    assert r["n_columns_total"] == 5
    assert len(r["vertical_rules"]) == 6
    assert r["ruling"]["color"] == "red"


@pytest.mark.parametrize("name", [
    "test_PL-WRu_I_F_366_layout_a.png",
    "test_PL-WRu_I_F_366_layout_a2.png",
    "test_PL-WRu_I_F_366_layout_a3.png",
])
def test_wru_ruling(name):
    r = run(name)
    assert r["written_above_top_line"] is False
    assert r["ruling"]["method"] == "ink"
    assert r["ruling"]["horizontal_visible"]
    # through-ruled pairs at top and bottom: 21 / 209 / 21 mm
    hd = r["distances_px"]["horizontal"]
    assert len(hd) == 3
    want = [21 / 251, 209 / 251, 21 / 251]
    assert all(abs(g / sum(hd) - w) < 0.02 for g, w in zip(hd, want))
    ws = r["written_space"]
    assert abs(ws["height_px"] / ws["width_px"] / (253 / 177) - 1) < 0.1


def test_mixed_page_has_zones():
    # prose (1 column) / a ruled table / prose: one zone per part
    r = run("image_with_ruller2.jpg")
    assert [z["n_text_columns"] for z in r["zones"]] == [1, 3, 1]
    assert abs(r["zones"][0]["n_lines"] - 14) <= 1
    tops = [z["polygon"][0][1] for z in r["zones"]]
    assert tops == sorted(tops)


def test_headings_between_two_column_blocks():
    r = run("test_img.png")
    assert [(z["kind"], z["n_text_columns"]) for z in r["zones"]] == [
        ("heading", 1), ("text", 2), ("heading", 1), ("text", 2)]
    # a white digital page: the whole image is the leaf
    assert r["page"]["width_px"] >= 0.95 * r["image"]["width"]


def test_ordinary_page_is_one_zone():
    for name in ("test_PL-WRu_I_F_366_layout_a.png", "test_landense_layout_a.png", "test_red1.jpg"):
        assert len(run(name)["zones"]) == 1


def test_print_is_not_ruled():
    # the frames of woodcuts and the straight edges of justified print are
    # no ruling
    r = run("test_real.png")
    assert r["n_text_columns"] == 2
    assert r["ruling"]["method"] is None
    assert len(r["vertical_rules"]) == 4


def test_marginal_notes_are_counted_not_columns():
    # "1 marg. L33ft." etc.: four notes, three lines each, none of them a column
    r = run("test_img3.png")
    m = r["marginalia"]
    assert (m["count"], m["left"], m["right"]) == (4, 2, 2)
    assert [i["n_lines"] for i in m["items"]] == [3, 3, 3, 3]
    assert all(z["n_columns_total"] == z["n_text_columns"] for z in r["zones"])
    # glosses beside a liturgical text (Landense, f. with "Ad dexteram altaris")
    b2 = run("test_landense_layout_b_2.png")["marginalia"]
    assert b2["count"] == 2 and b2["left"] == 2
    # the penwork of a large initial and an empty margin are no notes
    assert run("test_PL-WRu_I_F_366_layout_a3.png")["marginalia"]["count"] == 0
    assert run("test_landense_layout_b.png")["marginalia"]["count"] == 0


def test_dry_point_ruling_is_not_invented():
    r = run("test_landense_layout_b.png")
    assert r["ruling"]["method"] is None
    assert r["written_above_top_line"] is None


def test_mm_conversion_and_original_coordinates():
    plain = run("test_PL-WRu_I_F_366_layout_a.png")
    scaled = run("test_PL-WRu_I_F_366_layout_a.png", px_per_mm=2.0)
    assert scaled["mm"]["written_space"]["height"] == pytest.approx(plain["written_space"]["height_px"] / 2, abs=0.1)
    w, h = plain["image"]["width"], plain["image"]["height"]
    for x, y in plain["page"]["polygon"]:
        assert -2 <= x <= w + 2 and -2 <= y <= h + 2
    json.dumps(plain)  # JSON-serialisable


def test_page_segments_follow_the_leaf():
    r = run("test_PL-WRu_I_F_366_layout_a.png")
    seg = la.page_segments(r)
    (x0, _), (x1, _) = seg["width"]
    assert x1 - x0 == pytest.approx(r["page"]["width_px"], rel=0.05)


def test_layout_and_scale_api(tmp_path):
    from test_job_auto_resume import build_sandbox, run_in_sandbox
    root = str(tmp_path / "server")
    os.mkdir(root)
    build_sandbox(root)
    os.makedirs(os.path.join(root, "uploads", "project_1"), exist_ok=True)
    shutil.copy(os.path.join(IMG, "test_PL-WRu_I_F_366_layout_a.png"),
                os.path.join(root, "uploads", "project_1", "p01_1.png"))
    out = run_in_sandbox(root, '''
import json
from flask_jwt_extended import create_access_token
with K.app.app_context():
    img = Image.query.get(1)
    img.original = "uploads/project_1/p01_1.png"
    db.session.commit()
    tok = create_access_token(identity="1")
c = K.app.test_client()
H = {"Authorization": "Bearer " + tok}
r = c.post("/api/images/1/layout", headers=H)
assert r.status_code == 200, r.data
d = r.get_json()
assert d["layout"]["lines_per_page"] == 24 and d["px_per_mm"] is None
r = c.get("/api/images/1/photogrammetry", headers=H)
p = r.get_json()
assert len(p["suggested"]["width"]) == 2 and p["saved"] is None
r = c.put("/api/images/1/scale", headers=H, json={
    "phys_width_mm": 212, "phys_height_mm": 300, "px_per_mm": 2.6, "scale_source": "page",
    "segments": {"width": p["suggested"]["width"]}, "apply_to_project": True})
assert r.status_code == 200 and r.get_json()["project"]["px_per_mm"] == 2.6
d = c.get("/api/images/1/layout", headers=H).get_json()
assert d["px_per_mm"] == 2.6 and d["scale_source"] == "image" and d["phys_width_mm"] == 212
# the scale was set *after* the analysis: mm come from it all the same
ws = d["layout"]["written_space"]
assert abs(d["layout"]["mm"]["written_space"]["height"] - ws["height_px"] / 2.6) < 0.2
assert d["schematic"]["h"] and d["schematic"]["v"] and d["outdated"] is False
r = c.get("/api/images/1/layout/schematic.png", headers=H)
assert r.status_code == 200 and r.data[:4] == b"\\x89PNG"
assert "Layout-A_Codex_1.png" in r.headers["Content-Disposition"]
imgs = c.get("/api/projects/1/images", headers=H).get_json()
assert imgs[0]["has_layout"] and imgs[0]["px_per_mm"] == 2.6
proj = c.get("/api/projects/1", headers=H).get_json()
assert proj["page_height_mm"] == 300
print("API-OK")
''')
    assert "API-OK" in out


def test_manuscript_layout_queue_summary_and_export(tmp_path):
    """Queue two manuscripts, wait for the worker, check the grouped table,
    the export, that a later scale changes the mm on read, and the layout
    step after a transcription."""
    from test_job_auto_resume import build_sandbox, run_in_sandbox
    root = str(tmp_path / "server")
    os.mkdir(root)
    build_sandbox(root)
    up = os.path.join(root, "uploads")
    for i, name in enumerate(["test_PL-WRu_I_F_366_layout_a.png", "test_PL-WRu_I_F_366_layout_a2.png",
                              "test_landense_layout_c.png", "test_PL-WRu_I_F_366_layout_a3.png"], 1):
        shutil.copy(os.path.join(IMG, name), os.path.join(up, "m%d.png" % i))
    out = run_in_sandbox(root, '''
import json, time, io, zipfile
from flask_jwt_extended import create_access_token
from models import Project, LayoutJob
with K.app.app_context():
    # project 1: WRu, WRu, Landense C, WRu (pages 5-10 have no file)
    for i in range(1, 5):
        img = Image.query.filter_by(project_id=1, name="p%02d" % i).first()
        img.original = "uploads/m%d.png" % i
    db.session.commit()
    tok = create_access_token(identity="1")
c = K.app.test_client()
H = {"Authorization": "Bearer " + tok}
r = c.post("/api/layout-analysis/queue", headers=H, json={"project_ids": [1, 2]})
assert r.status_code == 200 and r.get_json()["queued"] == [1, 2], r.data
for _ in range(240):
    q = c.get("/api/layout-analysis/queue", headers=H).get_json()["jobs"]
    if all(j["status"] in ("completed", "failed") for j in q):
        break
    time.sleep(0.5)
assert [j["status"] for j in q if j["project_id"] in (1, 2)] == ["completed", "completed"], q
s = c.get("/api/projects/1/layout-summary", headers=H).get_json()
assert s["analyzed"] == 4 and not s["stale"], s
# WRu pages are layout A, the Landense page B: three runs A / B / A
assert [r["name"] for r in s["rows"]] == ["A", "B", "A"], s["rows"]
assert s["rows"][0]["where"] == "p01 - p02" and s["rows"][2]["where"] == "p04"
assert "px" in s["rows"][0]["written"]
assert [g["filename"] for g in s["groups"]] == ["Layout-A_Codex_1.png", "Layout-B_Codex_1.png"]
# photogrammetry afterwards: the table turns to mm without re-analysis
r = c.put("/api/images/%d/scale" % s["groups"][0]["representative"], headers=H,
          json={"phys_width_mm": 212, "phys_height_mm": 300, "px_per_mm": 2.4, "scale_source": "page",
                "apply_to_project": True})
s2 = c.get("/api/projects/1/layout-summary", headers=H).get_json()
assert "mm" in s2["rows"][0]["written"] and not s2["stale"], s2["rows"][0]
r = c.get("/api/projects/1/layout-summary/export.zip", headers=H)
assert r.status_code == 200
z = zipfile.ZipFile(io.BytesIO(r.data))
names = sorted(z.namelist())
assert names == ["Layout-A_Codex_1.png", "Layout-B_Codex_1.png", "Layout_Codex_1.csv"], names
csv_text = z.read("Layout_Codex_1.csv").decode("utf-8-sig")
assert csv_text.splitlines()[0].startswith("name,where in MS,how many columns,lines per page")
assert len(csv_text.splitlines()) == 4
r = c.get("/api/projects/1/layout-summary/schematic/B.png", headers=H)
assert r.status_code == 200 and r.data[:4] == b"\\x89PNG"
# a transcription stores the layout of its page as a side effect
with K.app.app_context():
    img = Image.query.filter_by(project_id=1, name="p01").first()
    img.layout_json = None
    img.layout_analyzed_at = None
    db.session.commit()
    K._layout_after_transcription(img)
    img = Image.query.filter_by(project_id=1, name="p01").first()
    assert img.layout_analyzed_at is not None and json.loads(img.layout_json)["lines_per_page"] == 24
    # a page whose analysis is current is not analysed again
    t = img.layout_analyzed_at
    K._layout_after_transcription(img)
    assert Image.query.get(img.id).layout_analyzed_at == t
s3 = c.get("/api/projects/1/layout-summary", headers=H).get_json()
assert s3["stale"]   # p01 was re-analysed after the grouping
s4 = c.post("/api/projects/1/layout-summary/regroup", headers=H).get_json()
assert not s4["stale"]
print("SUMMARY-OK")
''')
    assert "SUMMARY-OK" in out
