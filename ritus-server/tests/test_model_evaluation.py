import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import model_evaluation as me  # noqa: E402


def choose(lines):
    """Run the whole sample-page choice on a manuscript given as line counts."""
    n = len(lines)
    measured = [(i, lines[i]) for i in me.sample_indices(n)]
    idx, _info = me.pick_sample_page(measured, n)
    return idx


def test_single_page_fragment():
    assert choose([12]) == 0


def test_two_pages_prefers_fuller_page():
    assert choose([3, 20]) == 1


def test_calendar_at_start_is_never_chosen():
    # 12 calendar pages with 33 lines, then a sacramentary with ~22 lines.
    lines = [33] * 12 + [22, 21, 23, 22, 20, 24, 22, 21, 6, 22, 23, 22] * 8
    idx = choose(lines)
    assert idx >= 12
    assert 21 <= lines[idx] <= 26


def test_dense_page_in_the_middle_is_avoided():
    lines = [20] * 40
    lines[20] = 60          # a table in the middle
    lines[19] = 22
    idx = choose(lines)
    assert lines[idx] != 60
    assert lines[idx] >= 20


def test_slightly_above_median_wins():
    lines = [18, 19, 20, 21, 22, 23, 30, 19, 20, 18]
    idx = choose(lines)
    assert lines[idx] in (21, 22, 23)


def test_unknown_line_counts_fall_back_to_middle():
    n = 9
    measured = [(i, None) for i in me.sample_indices(n)]
    idx, info = me.pick_sample_page(measured, n)
    assert idx == 4
    assert info["median_lines"] is None


def test_large_manuscript_samples_are_capped_and_central():
    idx = me.sample_indices(800)
    assert len(idx) <= me.MAX_SAMPLED_PAGES
    assert all(200 <= i < 600 for i in idx)


def test_normalisation_ignores_markup_case_and_orthography():
    a = "<red>In uigilia</red> ⏎ <func>Collecta</func> Deus, qui nobis. ⏎"
    b = "in VIGILIA collecta deus qui nobis"
    assert me.normalize_for_comparison(a) == me.normalize_for_comparison(b)
    assert me.similarity_percent(a, b) == 100.0


def test_combining_marks_are_dropped():
    assert me.normalize_for_comparison("dñs") == "dns"


def test_similarity_scale():
    assert me.similarity_percent("abcd", "") == 0.0
    assert me.similarity_percent("", "") == 100.0
    assert 70 < me.similarity_percent("dominus uobiscum", "dominus uobiscun") < 100


def test_levenshtein_fallback_matches():
    assert me.levenshtein("kitten", "sitting") == 3


def test_best_result_skips_claude():
    results = [
        {"model_name": "claude-sonnet-5-5", "similarity": 97.0},
        {"model_name": "catmus-medieval.mlmodel", "similarity": 81.0},
        {"model_name": "TrOCR_Manicule_2026_Latin_Medieval", "similarity": 88.5},
        {"model_name": "en_best.mlmodel", "similarity": None},
    ]
    assert me.best_result(results) == ("TrOCR_Manicule_2026_Latin_Medieval", 88.5)


def test_lines_from_layout_counts_columns():
    assert me.lines_from_layout({"lines_written": 20, "n_text_columns": 2}) == 40
    assert me.lines_from_layout(None) is None
