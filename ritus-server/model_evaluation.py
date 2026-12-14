"""Automatic model selection: the pure parts (no Flask, no database).

The flow (driven from krakenServer.py):

  1. Pick one representative *sample page* of the manuscript
     (sample_indices + pick_sample_page) and remember it on the project.
  2. A good reference model (Claude, plain-text prompt - no tags, no ⏎)
     transcribes it. That text is the yardstick.
  3. Every candidate model transcribes the same page; each result is
     compared with the reference (similarity_percent: 100 % = identical
     after normalisation, 0 % = nothing in common).
  4. The best non-Claude model is what "Choose the best model for each
     manuscript" then transcribes the whole manuscript with.

Choosing the sample page
------------------------
The page must look like most of the manuscript. Two things make a page
unrepresentative:

  * position - front and back matter (flyleaves, a calendar, an index,
    later additions) sit at the ends of a codex, so only the middle half is
    looked at (the middle part, minus first/last page, for short ones);
  * amount of text - a page with a few lines (end of a section, a miniature)
    tells little, and an unusually dense one (a calendar or a table that
    happens to be in the middle, marginal notes) is a different kind of
    page. So the page whose text amount is a little above the median of the
    sampled pages is chosen ("full, ordinary page"), not the densest one.

The amount of text comes from the layout analysis (written lines x text
columns), which needs no transcription and no AI; when it is unavailable,
from the length of an existing transcription.
"""

import re
import statistics
import unicodedata

# At most this many pages are measured (layout analysis, ~1 s each), evenly
# spread over the middle of the manuscript - enough for a stable median.
MAX_SAMPLED_PAGES = 15
# A page with fewer lines than this is not a text page (blank, miniature).
MIN_LINES = 4
# Aim a little above the median: a full ordinary page, not a short one.
TARGET_ABOVE_MEDIAN = 1.10
# Pages with more than this times the median are another kind of page
# (calendar, table, dense notes) and are only used when nothing else is left.
MAX_ABOVE_MEDIAN = 1.5
# Pages with less than this times the median (section ends) are left out too.
MIN_OF_MEDIAN = 0.6
# Rough characters per manuscript line, to turn a transcription into lines
# when there is no layout analysis.
CHARS_PER_LINE = 45.0

# Fallback cost of one page (USD) when the key has no usage history yet -
# measured on Ritus pages (image ~8k input tokens, effort "high").
DEFAULT_PAGE_COST_USD = {
    "claude-opus-5-5": 0.06,
    "claude-sonnet-5-5": 0.02,
}


# --------------------------------------------------------------------------- #
# Sample page
# --------------------------------------------------------------------------- #

def candidate_window(n):
    """(start, end) indices (end exclusive) of the pages a sample may come
    from, in a manuscript of n pages."""
    if n <= 4:
        return 0, n
    if n <= 12:
        return 1, n - 1               # skip cover / flyleaf at both ends
    return int(n * 0.25), max(int(n * 0.25) + 1, int(round(n * 0.75)))


def sample_indices(n, max_samples=MAX_SAMPLED_PAGES):
    """Indices of the pages to measure, evenly spread over the window,
    nearest to the middle first (so a capped run still has the centre)."""
    start, end = candidate_window(n)
    width = end - start
    if width <= 0:
        return []
    if width <= max_samples:
        idx = list(range(start, end))
    else:
        step = width / float(max_samples)
        idx = sorted({start + int(step * k + step / 2) for k in range(max_samples)})
    centre = (n - 1) / 2.0
    return sorted(idx, key=lambda i: (abs(i - centre), i))


def pick_sample_page(measured, n):
    """Choose the sample page.

    measured: list of (index, amount) - amount = lines of text on the page
    (None when unknown). n: pages in the manuscript.
    Returns (index, info) where info explains the choice for the UI."""
    if not measured:
        return None, {"reason": "no pages"}
    centre = (n - 1) / 2.0
    known = [(i, a) for i, a in measured if a is not None]
    text_pages = [(i, a) for i, a in known if a >= MIN_LINES]
    if not text_pages:
        # Nothing measurable (no layout, no transcription) - the middle page.
        i = min((i for i, _a in measured), key=lambda i: (abs(i - centre), i))
        return i, {"reason": "middle page (line counts unavailable)", "median_lines": None}

    median = statistics.median(a for _i, a in text_pages)
    ordinary = [(i, a) for i, a in text_pages
                if MIN_OF_MEDIAN * median <= a <= MAX_ABOVE_MEDIAN * median]
    pool = ordinary or text_pages
    target = median * TARGET_ABOVE_MEDIAN

    def score(item):
        i, a = item
        # Below the median costs more than above it (a short page is the
        # worse sample); being far from the centre is a mild tie-breaker.
        diff = (a - target) / target
        penalty = abs(diff) * (1.0 if diff >= 0 else 1.5)
        return penalty + 0.15 * abs(i - centre) / max(1.0, n), i

    i, a = min(pool, key=score)
    return i, {
        "reason": "a full ordinary page from the middle of the manuscript",
        "median_lines": round(median, 1),
        "lines": a,
        "sampled": len(measured),
    }


def lines_from_layout(layout):
    """Lines of text on a page from its layout analysis, or None."""
    if not layout:
        return None
    written = layout.get("lines_written")
    if written is None:
        return None
    cols = max(1, int(layout.get("n_text_columns") or 1))
    return int(written) * cols


def lines_from_text(text):
    if not text or not text.strip():
        return None
    plain = re.sub(r"<[^>]+>", "", text).replace("⏎", " ")
    return int(round(len(plain.strip()) / CHARS_PER_LINE))


# --------------------------------------------------------------------------- #
# Comparison
# --------------------------------------------------------------------------- #

_TAG_RE = re.compile(r"<[^>]+>")


def normalize_for_comparison(text):
    """What is left of a transcription when only the reading matters.

    Markup (<red>, <func>, <subrub>), prayer breaks (⏎), "[...]", case,
    punctuation, digits, accents/combining marks (NFD models), u/v and i/j
    are not differences in reading, so they are removed or unified. Word
    boundaries are kept: merged or split words are real errors."""
    if not text:
        return ""
    t = _TAG_RE.sub(" ", text)
    t = t.replace("⏎", " ").replace("[...]", " ").replace("…", " ")
    t = t.replace("æ", "ae").replace("Æ", "ae").replace("œ", "oe").replace("Œ", "oe")
    t = t.replace("ſ", "s").replace("ꝛ", "r")
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.lower().replace("v", "u").replace("j", "i")
    t = re.sub(r"[^a-z\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def levenshtein(a, b):
    try:
        from rapidfuzz.distance import Levenshtein as _L
        return _L.distance(a, b)
    except ImportError:
        pass
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity_percent(reference, candidate):
    """100 * (1 - distance / longer length), after normalisation."""
    a = normalize_for_comparison(reference)
    b = normalize_for_comparison(candidate)
    if not a and not b:
        return 100.0
    longest = max(len(a), len(b))
    return round(100.0 * (1.0 - levenshtein(a, b) / float(longest)), 1)


def is_claude(model_name):
    return isinstance(model_name, str) and model_name.startswith("claude-")


def best_result(results, exclude_claude=True):
    """(model, similarity) of the best result, Claude models skipped (they
    are too expensive to transcribe whole manuscripts by default)."""
    pool = [r for r in results if r.get("similarity") is not None
            and not (exclude_claude and is_claude(r["model_name"]))]
    if not pool:
        return None, None
    r = max(pool, key=lambda r: r["similarity"])
    return r["model_name"], r["similarity"]
