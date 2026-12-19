import sys
import subprocess
import argparse
import os
import hashlib
import logging
import logging.handlers
import json
import math
import re
import random
import time
from dataclasses import replace
import cv2
import torch
import numpy as np
import webbrowser
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_from_directory, Response, make_response
from flask_cors import CORS
from flask_jwt_extended import JWTManager, jwt_required, create_access_token, get_jwt_identity
from PIL import Image as PILImage
from PIL import ImageFile
import threading
from datetime import datetime as _datetime
from threading import Timer, Thread
from concurrent.futures import ThreadPoolExecutor
from flask_caching import Cache
from config import SERVER_URL, ADMIN_USERNAME, ADMIN_PASSWORD, SECRET_KEY

# Importy lokalne
from models import db, User, Project, ProjectSharing, Image, Content, BatchProcessing, BulkAiJob, IiifDownloadJob, BatchTranscribeJob, ClaudeKey, ClaudeKeyShare, ClaudeUsage, LayoutJob, ModelEvaluation, ModelEvaluationResult
from download_iiif import run_iiif_download, build_local_manifest, local_manifest_path, local_texts_path, LOCAL_MANIFEST_SCHEME
from transcription_autofix import apply_autofix
from memory_governor import MemoryGovernor, available_memory_mb, process_rss_mb
import trocr_recognizer
import model_registry
import claude_transcriber
import model_evaluation

# Registry of stop events keyed by project_id for IIIF background downloads
_iiif_stop_events = {}
# Domain-based serialisation: only one download per domain at a time
_iiif_running_by_domain = {}  # domain -> project_id currently running

# Registry of stop events for background transcription jobs
_transcribe_stop_events = {}  # project_id -> threading.Event
# Global serialisation lock: one project transcribes at a time (others wait as "pending")
_transcribe_lock = threading.Lock()
# Lock protecting OCR/baseline model loading; inference itself is read-only (thread-safe)
_ocr_model_lock = threading.Lock()

# Job status used for rows left behind by a process that died (restart, crash,
# OOM kill). Those threads are gone, so the row is a tombstone, not a live job.
STATUS_INTERRUPTED = "interrupted"
# When this process came up. Reported by /api/jobs/diagnostics so a job row can
# be compared against the lifetime of the process that supposedly owns it.
SERVER_PROCESS_STARTED_AT = _datetime.utcnow()
# Statuses that mean "a thread should be working on this right now"
ACTIVE_TRANSCRIBE_STATUSES = ("running", "pending")
ACTIVE_IIIF_STATUSES = ("running", "pending", "waiting")

# A job interrupted by a restart is picked up again automatically when the
# server comes back (see auto_resume_interrupted_jobs at the bottom of this
# file). The counter is the brake: if the server keeps dying inside the same
# job - an OOM kill on one huge page is the usual cause - resuming it forever
# would be a crash loop that also starves every other project. After this many
# resumes that made no progress at all, the job is left "interrupted" and the
# user gets the manual Resume button back.
MAX_AUTO_RESUMES = 3


def _transcribe_job_is_live(project_id):
    """True when *this* process still has a thread registered for the job.

    The stop-event registry lives in memory, so it is the only honest answer to
    "is something actually transcribing?". A job row saying "running" with no
    entry here is a leftover from a previous process and must not block a
    restart - that is what made Transcribe All permanently unstartable.
    """
    return project_id in _transcribe_stop_events


def _iiif_job_is_live(project_id):
    """True when this process still has a download thread for the project."""
    return (
        project_id in _iiif_stop_events
        or project_id in _iiif_running_by_domain.values()
    )


def _iiif_domain(url):
    """Return lowercase netloc (domain) from a URL."""
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return url


def _load_domain_config():
    """Load domain_config.json from the server directory. Returns empty dict if missing."""
    config_path = os.path.join(os.path.dirname(__file__), "domain_config.json")
    try:
        with open(config_path) as f:
            return json.load(f)
    except Exception:
        return {}


def _launch_iiif_thread(project_id, job_id, iiif_url, upload_folder, start_page):
    """Create stop-event, register the domain as busy, and start the download thread."""
    domain = _iiif_domain(iiif_url)
    _iiif_running_by_domain[domain] = project_id

    # Read per-domain sleep/timeout from domain_config.json
    domain_cfg = _load_domain_config().get(domain, {})
    sleep_seconds = domain_cfg.get("sleep_seconds", 0)
    request_timeout = domain_cfg.get("timeout", 60)

    stop_event = threading.Event()
    _iiif_stop_events[project_id] = stop_event

    def on_progress(current_page, total_pages, status, error=None):
        with app.app_context():
            j = IiifDownloadJob.query.get(job_id)
            if j is None:
                return
            j.current_page = current_page
            j.total_pages = total_pages
            j.status = status
            if error:
                j.error_message = error
            db.session.commit()
        if status in ("completed", "failed", "cancelled"):
            _iiif_stop_events.pop(project_id, None)
            _iiif_running_by_domain.pop(domain, None)
            _promote_waiting_domain(domain)

    thread = Thread(
        target=run_iiif_download,
        kwargs=dict(
            project_id=project_id,
            iiif_url=iiif_url,
            upload_folder=upload_folder,
            start_page=start_page,
            flask_app=app,
            on_progress=on_progress,
            stop_event=stop_event,
            sleep_seconds=sleep_seconds,
            request_timeout=request_timeout,
        ),
        daemon=True,
    )
    thread.start()


def _promote_waiting_domain(domain):
    """Find the oldest waiting job for *domain* and start it."""
    with app.app_context():
        waiting = (
            IiifDownloadJob.query
            .filter_by(status="waiting")
            .order_by(IiifDownloadJob.id.asc())
            .all()
        )
        for job in waiting:
            project = Project.query.get(job.project_id)
            if project and project.iiif_url and _iiif_domain(project.iiif_url) == domain:
                job.status = "pending"
                db.session.commit()
                logger.info(f"Promoting waiting IIIF job for project {project.id} (domain {domain})")
                _launch_iiif_thread(
                    project.id, job.id, project.iiif_url,
                    app.config["UPLOAD_FOLDER"], job.start_page
                )
                return
import batch_analysis
from batch_analysis import batch_process_project
from image_processing import (
    split_line_boundary_by_color, line_redness_profile, pick_red_sensitivity,
    red_sensitivity_to_threshold, DEFAULT_RED_SENSITIVITY,
)
from multi_column_layout import reorder_lines_for_multi_column, detect_column_bands
import layout_parser_preprocessing
from ai_tools import gpt_autofix
from secret_user_api_key import user_api_key
from cache_config import cache, init_cache

# --- KONFIGURACJA LOGOWANIA ---
# When running under `python3 krakenServer.py` directly, basicConfig's
# default StreamHandler is enough (you see it in the terminal). But when
# this runs as a background service (e.g. via run_server.sh with no
# attached terminal, or under Gunicorn), stdout/stderr is often not
# captured anywhere, which is why "there is no log in the directory of the
# software" - nothing was ever writing one. This adds a rotating log file
# (ritus-server/logs/server.log) in addition to the console, so logs always
# land somewhere on disk regardless of how the process is started.
_LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_LOG_DIR, exist_ok=True)
_LOG_FILE = os.path.join(_LOG_DIR, "server.log")

_log_formatter = logging.Formatter(
    "%(asctime)s %(levelname)s [%(name)s] %(message)s"
)
_file_handler = logging.handlers.RotatingFileHandler(
    _LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5
)
_file_handler.setFormatter(_log_formatter)

logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler(), _file_handler])
logger = logging.getLogger(__name__)
logger.info("Logging to console and to %s", _LOG_FILE)

# Log, once at startup, exactly which reordering strategy is available in
# *this* environment. "Enhanced multi column detection" prefers
# layout_parser_preprocessing (a real layout-detection model) and only
# falls back to the pure-geometry heuristic in multi_column_layout.py if
# layoutparser isn't importable or its model can't load. If local and
# production give different results for the same image, this line is the
# first thing to compare between the two environments' logs.
logger.info(
    "LayoutParser available: %s (import_error=%r); LAYOUT_MODEL_CONFIG=%s; "
    "RITUS_ENABLE_LAYOUTPARSER=%s (opt-in, defaults to off - geometric "
    "fallback is used unless this is set)",
    layout_parser_preprocessing.LAYOUTPARSER_AVAILABLE,
    layout_parser_preprocessing._import_error,
    layout_parser_preprocessing.LAYOUT_MODEL_CONFIG,
    layout_parser_preprocessing.ENABLE_LAYOUTPARSER,
)

# Log the exact dependency versions this process is running with. kraken's
# blla segmentation (region/baseline post-processing, default thresholds)
# has changed across major versions, so if local and production disagree on
# segmentation/reading order despite identical code and an identical
# blla.mlmodel file, a version mismatch here is the next thing to check -
# see easy_install.sh/easy_install_mac.sh, which pin kraken==7.3. kraken 7
# is required: user fine-tuned models in models/custom/ are kraken 7
# safetensors files (model_registry.load_recognizer).
try:
    from importlib.metadata import version as _pkg_version
    _kraken_version = _pkg_version("kraken")
except Exception as _kraken_version_exc:
    _kraken_version = f"not importable ({_kraken_version_exc!r})"
logger.info(
    "Dependency versions: kraken=%s, torch=%s, numpy=%s, cv2=%s",
    _kraken_version, torch.__version__, np.__version__, cv2.__version__,
)

# --- PARSOWANIE ARGUMENTÓW ---
parser = argparse.ArgumentParser()
parser.add_argument('--no-kraken', action='store_true', help='Disable kraken OCR')
args, unknown = parser.parse_known_args()
NO_KRAKEN = args.no_kraken

def get_model_path(model_name):
    local_path = os.path.join("models", model_name)
    if os.path.exists(local_path): return local_path
    user_home = os.path.expanduser("~")
    app_support_path = os.path.join(user_home, "Library", "Application Support", "kraken", model_name)
    return app_support_path if os.path.exists(app_support_path) else None

if not NO_KRAKEN:
    from kraken import binarization, rpred, pageseg, blla
    from kraken.lib import vgsl
    from kraken.lib.models import load_any
    from kraken.containers import BaselineLine, Segmentation

# --- INICJALIZACJA FLASK ---
app = Flask(__name__, static_folder="static", static_url_path="/")
CORS(app, resources={
    r"/api/*": {
        "origins": "*",
        "allow_headers": ["Content-Type", "Authorization"],
        "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        # downloads (layout diagrams, zip) carry their file name here
        "expose_headers": ["Content-Disposition"],
    }
})

# JWT Configuration
app.config["JWT_SECRET_KEY"] = SECRET_KEY
from datetime import timedelta
app.config["JWT_ACCESS_TOKEN_EXPIRES"] = timedelta(minutes=10080)  # 7 days
jwt = JWTManager(app)

# Konfiguracja Gunicorn Logging
if __name__ != '__main__':
    gunicorn_logger = logging.getLogger('gunicorn.error')
    app.logger.handlers = gunicorn_logger.handlers
    app.logger.setLevel(gunicorn_logger.level)

# --- KONFIGURACJA BAZY I CACHE ---
# Dodajemy timeout=20 dla SQLite, aby uniknąć blokad
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///projects.db?timeout=20"
app.config["UPLOAD_FOLDER"] = "uploads"
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024 

db.init_app(app)
cache = init_cache(app)

def init_database():
    """Initialize database tables and create admin user if needed."""
    with app.app_context():
        db.create_all()
        # Create admin user if not exists
        admin_user = User.query.filter_by(username=ADMIN_USERNAME).first()
        if not admin_user:
            admin_user = User(username=ADMIN_USERNAME, is_admin=True)
            admin_user.set_password(ADMIN_PASSWORD)
            db.session.add(admin_user)
            db.session.commit()
            logger.info("Admin user created")

# Columns added after the first deployments. The database is created with
# db.create_all(), which adds missing *tables* but never missing *columns*, so
# an existing projects.db would keep the old job tables and every query would
# fail with "no such column". Adding them here keeps upgrades a plain restart.
_ADDED_JOB_COLUMNS = {
    "batch_transcribe_job": {
        "options_json": "TEXT",
        "auto_resume_count": "INTEGER DEFAULT 0",
        "auto_resume_mark": "INTEGER DEFAULT 0",
    },
    "iiif_download_job": {
        "auto_resume_count": "INTEGER DEFAULT 0",
        "auto_resume_mark": "INTEGER DEFAULT 0",
    },
    # Splits "what the model produced" from "what a human is editing" (see
    # Image in models.py) - older databases only ever had transcribed_text.
    "batch_processing": {
        "method": "VARCHAR(10)",
        "auto_resume_count": "INTEGER DEFAULT 0",
    },
    "project": {
        "red_sensitivity": "FLOAT",
        "red_sensitivity_source": "VARCHAR(10)",
        "table_structure": "VARCHAR(20) NOT NULL DEFAULT 'content'",
        "page_width_mm": "FLOAT",
        "page_height_mm": "FLOAT",
        "px_per_mm": "FLOAT",
        "layout_summary_json": "TEXT",
        "layout_summary_at": "DATETIME",
        "model_eval_image_id": "INTEGER",
        "model_eval_image_source": "VARCHAR(10)",
    },
    "image": {
        "human_edited": "BOOLEAN DEFAULT 0",
        "auto_transcribed_text": "TEXT",
        "model_name": "VARCHAR(100)",
        "auto_transcribed_at": "DATETIME",
        "phys_width_mm": "FLOAT",
        "phys_height_mm": "FLOAT",
        "px_per_mm": "FLOAT",
        "scale_source": "VARCHAR(10)",
        "photogrammetry_json": "TEXT",
        "layout_json": "TEXT",
        "layout_analyzed_at": "DATETIME",
    },
}


def ensure_job_columns():
    """Add any columns this version needs but an older database lacks."""
    with app.app_context():
        inspector = db.inspect(db.engine)
        existing_tables = set(inspector.get_table_names())
        added = []
        for table, columns in _ADDED_JOB_COLUMNS.items():
            if table not in existing_tables:
                continue  # create_all just made it with every column
            present = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name in present:
                    continue
                db.session.execute(
                    db.text("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))
                )
                added.append("%s.%s" % (table, name))
        if added:
            db.session.commit()
            logger.info("Schema upgrade: added column(s) %s", ", ".join(added))
        # Every per-project query filters on project_id; without these each
        # one scans the whole (large) image table - ruinous at hundreds of
        # projects. Idempotent, so safe on every start.
        for table in ("image", "content", "project_sharing", "iiif_download_job", "batch_transcribe_job"):
            if table in existing_tables:
                db.session.execute(db.text(
                    "CREATE INDEX IF NOT EXISTS ix_%s_project_id ON %s (project_id)" % (table, table)
                ))
        db.session.commit()


def reconcile_stale_jobs():
    """Retire job rows whose worker threads died with a previous process.

    Background downloads and transcriptions run as plain daemon threads, so a
    restart (deploy, `systemctl restart kraken_flask`, crash, OOM kill) kills
    every worker while their rows in the database still read "running",
    "pending" or "waiting". Nothing ever revisited those rows, so:

      * the UI showed a progress bar that could never move, and
      * POST /batch-transcribe answered 409 "Transcription already running"
        forever, which is why restarting the server did not help.

    Run once at import, before any request is served, so the database agrees
    with reality: no thread means no job. The rows keep their progress counters
    so the job can pick up where it stopped.

    This pass only marks the rows. Restarting them is a separate step
    (auto_resume_interrupted_jobs), which has to wait until the whole module is
    imported - the worker function and the memory governor it uses are defined
    further down this file.

    NOTE: this assumes a single application process. Under Gunicorn the server
    must run with one worker (the job threads and their registries live in
    process memory anyway); with several workers each would wipe the others'
    live jobs here.
    """
    with app.app_context():
        transcribe_stale = BatchTranscribeJob.query.filter(
            BatchTranscribeJob.status.in_(ACTIVE_TRANSCRIBE_STATUSES)
        ).all()
        for job in transcribe_stale:
            was = job.status
            job.status = STATUS_INTERRUPTED
            job.error_message = (
                "Server restarted while this job was %s - pages already "
                "transcribed are kept, resuming from there." % was
            )

        iiif_stale = IiifDownloadJob.query.filter(
            IiifDownloadJob.status.in_(ACTIVE_IIIF_STATUSES)
        ).all()
        for job in iiif_stale:
            job.status = STATUS_INTERRUPTED
            job.error_message = (
                "Server restarted while this download was running - resuming "
                "from page %s." % ((job.current_page or 0) + 1)
            )

        # Process Table analyses and the bulk AI autofix are threads too.
        batch_stale = BatchProcessing.query.filter(
            BatchProcessing.status.in_(("running", "pending"))
        ).all()
        for job in batch_stale:
            job.status = STATUS_INTERRUPTED
            job.error_message = "Server restarted during the analysis - it is run again from the start."
        ai_stale = BulkAiJob.query.filter(BulkAiJob.status.in_(("running", "pending"))).all()
        for job in ai_stale:
            job.status = STATUS_INTERRUPTED
            job.error_message = "Server restarted during AI autofix - continuing from page %s." % ((job.done or 0) + 1)
        # Layout analysis is a queue: a job cut short simply goes back in it
        # (pages already analysed are not analysed again).
        layout_stale = LayoutJob.query.filter(LayoutJob.status == "running").all()
        for job in layout_stale:
            job.status = "pending"
        if layout_stale:
            db.session.commit()
        # Model evaluations: a queued one goes back in its queue (the reference
        # text, if already paid for, is reused); one run inside a "best model
        # for each manuscript" transcription is redone by that job's resume.
        eval_stale = ModelEvaluation.query.filter(ModelEvaluation.status.in_(("running", "pending"))).all()
        for ev in eval_stale:
            if ev.queued:
                ev.status = "pending"
            else:
                ev.status = "failed"
                ev.error_message = "Server restarted during the evaluation"
        if eval_stale:
            db.session.commit()
        if batch_stale or ai_stale:
            db.session.commit()
            logger.warning("Startup reconciliation: marked %d table analysis(es) and %d AI autofix job(s) as interrupted",
                           len(batch_stale), len(ai_stale))

        if transcribe_stale or iiif_stale:
            db.session.commit()
            logger.warning(
                "Startup reconciliation: marked %d transcription job(s) and "
                "%d download job(s) as interrupted (projects %s / %s). Their "
                "worker threads did not survive the last restart.",
                len(transcribe_stale),
                len(iiif_stale),
                [j.project_id for j in transcribe_stale],
                [j.project_id for j in iiif_stale],
            )
        else:
            logger.info("Startup reconciliation: no stale background jobs found")


# Initialize database for both direct run and Gunicorn
init_database()
ensure_job_columns()
reconcile_stale_jobs()

ImageFile.LOAD_TRUNCATED_IMAGES = True
if not os.path.exists(app.config["UPLOAD_FOLDER"]):
    os.makedirs(app.config["UPLOAD_FOLDER"])

# --- OPTYMALIZACJA SQLITE (Tryb WAL) ---
def enable_wal(app):
    with app.app_context():
        with db.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.exec_driver_sql("PRAGMA synchronous=NORMAL")

# --- MODELE KRAKEN (Globalne ładowanie) ---
selected_device = "cuda:0" if torch.cuda.is_available() else "cpu"
# Bounds how many pages may be inside kraken at once, so a batch job cannot
# over-commit the machine's RAM and get the whole service OOM-killed.
_page_admission = MemoryGovernor(config_loader=_load_domain_config, device=selected_device)
if selected_device == "cuda:0":
    # Cap how much of the GPU kraken transcription can claim, so it always
    # leaves headroom for Ollama (a separate process on the same GPU) to
    # load its model without hitting a CUDA OOM. Configure via config.py
    # KRAKEN_GPU_MEMORY_FRACTION or env var of the same name (0.0-1.0).
    try:
        import config as _config

        fraction_setting = getattr(_config, "KRAKEN_GPU_MEMORY_FRACTION", None)
        if fraction_setting is None:
            fraction_setting = os.environ.get("KRAKEN_GPU_MEMORY_FRACTION", 0.6)
        fraction = float(fraction_setting)
        torch.cuda.set_per_process_memory_fraction(fraction, device=0)
        logger.info(
            "Capped kraken GPU memory to %.0f%% of device 0 to leave headroom for Ollama",
            fraction * 100,
        )
    except (ValueError, RuntimeError) as e:
        logger.warning("Could not cap kraken GPU memory fraction: %s", e)
baseline_model = None
ocr_model = None
last_ocr_model_name = None
MODEL_PATHS = {}

if not NO_KRAKEN:
    MODEL_PATHS = {
        "Tridis_Medieval_EarlyModern.mlmodel": get_model_path("Tridis_Medieval_EarlyModern.mlmodel"),
        "cremma-generic-1.0.1.mlmodel": get_model_path("cremma-generic-1.0.1.mlmodel"),
        "ManuMcFondue.mlmodel": get_model_path("ManuMcFondue.mlmodel"),
        "catmus-medieval.mlmodel": get_model_path("catmus-medieval.mlmodel"),
        "catmus-print-fondue-large.mlmodel": get_model_path("catmus-print-fondue-large.mlmodel"),
        
        "McCATMuS_nfd_nofix_V1.mlmodel": get_model_path("McCATMuS_nfd_nofix_V1.mlmodel"),
        "lectaurep_base.mlmodel": get_model_path("lectaurep_base.mlmodel"),
        "peraire2_ft_MMCFR.mlmodel": get_model_path("peraire2_ft_MMCFR.mlmodel"),
        "german_handwriting.mlmodel": get_model_path("german_handwriting.mlmodel"),
        "en_best.mlmodel": get_model_path("en_best.mlmodel"),
        "blla.mlmodel": get_model_path("blla.mlmodel"),
    }
    # Plus whatever sits in models/custom/ (see model_registry); rescanned by
    # refresh_custom_models() whenever the model list is asked for.
    MODEL_PATHS.update(model_registry.scan_custom_models())
    logger.info("Custom models: %s", sorted(m for m in MODEL_PATHS if model_registry.is_custom_model(m)) or "none")
    # TrOCR models sit alongside the kraken ones in the client's model list
    # but need `transformers`; log once at startup whether they can be used,
    # so a "TrOCR support requires..." error later has context.
    logger.info(
        "TrOCR models available: %s (transformers importable: %s, weights cache: %s)",
        sorted(trocr_recognizer.TROCR_MODELS),
        trocr_recognizer.trocr_available(),
        trocr_recognizer.TROCR_CACHE_DIR,
    )

    # Uwaga: Ładowanie ciężkich modeli lepiej robić wewnątrz pierwszej prośby 
    # lub użyć preload_app w Gunicorn, aby nie dublować RAM-u
    baseline_model_path = MODEL_PATHS.get("blla.mlmodel")
    logger.info(f"Baseline model path: {baseline_model_path}")
    if baseline_model_path and os.path.exists(baseline_model_path):
        # models/ is gitignored, so this file isn't version-controlled -
        # nothing guarantees local and production have the same bytes here.
        # Log its fingerprint so the two environments can be diffed directly.
        try:
            _stat = os.stat(baseline_model_path)
            with open(baseline_model_path, "rb") as _f:
                _sha256 = hashlib.sha256(_f.read()).hexdigest()
            logger.info(
                "blla.mlmodel fingerprint: size=%d sha256=%s mtime=%s",
                _stat.st_size, _sha256, _stat.st_mtime,
            )
        except Exception:
            logger.exception("Failed to fingerprint baseline model file")

    if baseline_model_path:
        try:
            temp_model = vgsl.TorchVGSLModel.load_model(baseline_model_path)
            if temp_model is not None:
                if hasattr(temp_model, 'to'):
                    converted = temp_model.to(device=selected_device)
                    baseline_model = converted if converted is not None else temp_model
                else:
                    baseline_model = temp_model
                logger.info(f"Baseline model loaded successfully. Type: {type(baseline_model)}")
            else:
                logger.error("vgsl.TorchVGSLModel.load_model returned None at startup")
        except Exception as e:
            logger.error(f"Failed to load baseline model: {e}")
    else:
        logger.error("Baseline model path not found! 'models/blla.mlmodel' is missing.")

def refresh_custom_models():
    """Re-read models/custom/ into MODEL_PATHS (in place - other code holds
    the dict): new files appear, removed ones disappear. Returns the custom
    model ids."""
    if NO_KRAKEN:
        return []
    found = model_registry.scan_custom_models()
    for name in [m for m in MODEL_PATHS if model_registry.is_custom_model(m) and m not in found]:
        MODEL_PATHS.pop(name, None)
    MODEL_PATHS.update(found)
    return list(found)


def resolve_model_path(model_name):
    """Path of a kraken model, or None. A custom model not seen yet (file
    added after startup) or gone (file removed) is looked up again."""
    path = MODEL_PATHS.get(model_name)
    if model_registry.is_custom_model(model_name) and (not path or not os.path.exists(path)):
        refresh_custom_models()
        path = MODEL_PATHS.get(model_name)
    return path


### Color separation: #######################################################

################################### START OF SERVER:############################

# Only define kraken-dependent functions if not NO_KRAKEN
if not NO_KRAKEN:
    def segment_detected_columns_independently(image, initial_lines, column_gap_ratio=0.045):
        """Re-run blla on two body-column crops when it joined their text.

        Line reordering cannot undo an OCR crop that already contains both
        columns.  This keeps a centred title from the full-page pass, then
        segments the body in independent left/right image crops.
        """
        bands = detect_column_bands(initial_lines, image.width, column_gap_ratio=column_gap_ratio)
        if len(bands) != 2:
            return None
        (left_edge, left_right), (right_left, right_edge) = bands
        gutter = int(round((left_right + right_left) / 2.0))
        if gutter <= 0 or gutter >= image.width:
            return None

        def bbox(line):
            points = getattr(line, "boundary", None) or getattr(line, "baseline", None)
            xs = [point[0] for point in points]
            ys = [point[1] for point in points]
            return min(xs), min(ys), max(xs), max(ys)

        first = min(initial_lines, key=lambda line: bbox(line)[1])
        x0, _y0, x1, title_bottom = bbox(first)
        # Preserve only a genuinely centred header. A normal first body line
        # should not be removed before column segmentation.
        is_centered_header = (
            x0 > left_edge + 0.15 * (left_right - left_edge)
            and x1 < right_edge - 0.15 * (right_edge - right_left)
            and x0 < gutter < x1
        )
        body_top = max(0, int(title_bottom) - 2) if is_centered_header else 0
        result = [first] if is_centered_header else []

        for side, crop_box, offset in (
            ("left", (0, body_top, gutter, image.height), (0, body_top)),
            ("right", (gutter, body_top, image.width, image.height), (gutter, body_top)),
        ):
            column_segmentation = blla.segment(
                image.crop(crop_box), model=baseline_model, device=selected_device,
                text_direction="horizontal-tb",
            )
            for line in sorted(column_segmentation.lines, key=lambda item: bbox(item)[1]):
                result.append(replace(
                    line,
                    id=f"{line.id}:{side}",
                    baseline=[(x + offset[0], y + offset[1]) for x, y in line.baseline],
                    boundary=[(x + offset[0], y + offset[1]) for x, y in line.boundary],
                ))
        logger.info(
            "Segmented two detected body columns independently: %d -> %d lines",
            len(initial_lines), len(result),
        )
        return result

    def serialize_segmentation(segmentation):
        serialized_lines = []
        if segmentation is None:
            return []
        if not hasattr(segmentation, 'lines'):
            return []
        for line in segmentation.lines:
            serialized_lines.append({
                "id": line.id,
                "baseline": line.baseline,
                "boundary": line.boundary,
                "text": line.text,
                "base_dir": line.base_dir,
                "type": line.type,
                "imagename": line.imagename,
                "tags": line.tags,
                "split": line.split,
                "regions": line.regions,
            })
        return serialized_lines

    # The recognition models mark a genuine end-of-line word-wrap (a word
    # broken across a physical printed line) with a trailing "¬". That's a
    # print-layout artifact, not part of the word, so fold it back into a
    # single continuous word rather than showing it in the transcription.
    LINE_WRAP_HYPHEN = "¬"

    def dehyphenate_line_texts(texts):
        """Merge consecutive line texts split by a genuine line-wrap hyphen.

        ``texts`` must already be in reading order. Returns a new list
        where any text ending in LINE_WRAP_HYPHEN has that mark dropped and
        is glued directly (no space) onto the following text.
        """
        merged = []
        pending = None
        for text in texts:
            if pending is not None:
                text = pending + text.lstrip()
                pending = None
            stripped = text.rstrip()
            if stripped.endswith(LINE_WRAP_HYPHEN):
                pending = stripped[:-1]
            else:
                merged.append(text)
        if pending is not None:
            merged.append(pending)
        return merged

    def should_ignore_line(line, width, ignore_edges):
        if not ignore_edges:
            return False
        if not line.baseline:
            return True
        xs = [p[0] for p in line.baseline]
        min_x = min(xs)
        max_x = max(xs)
        line_width = max_x - min_x
        
        is_short = line_width < (0.25 * width)
        near_edge = (min_x < 0.05 * width) or (max_x > 0.95 * width)
        
        return is_short and near_edge

    def transcribe_image(image_file, model_name, ignore_edges=False, enhanced_multi_column=False, column_gap_ratio=0.045):
        global baseline_model, last_ocr_model_name, ocr_model, selected_device

        import time
        start_time = time.time()
        # TrOCR models are not kraken .mlmodel files: they are HuggingFace
        # checkpoints loaded by trocr_recognizer, and only the recognition
        # step differs - segmentation below is kraken's either way.
        use_trocr = trocr_recognizer.is_trocr_model(model_name)
        if use_trocr:
            if not trocr_recognizer.trocr_available():
                logger.error("TrOCR model %s requested but transformers is not installed", model_name)
                return "TrOCR support requires the 'transformers' package", 500
        else:
            model_path = resolve_model_path(model_name)
            if not model_path:
                logger.error(f"Model not found: {model_name}")
                return "Model not found", 400

            cache_key = model_registry.model_cache_key(model_name, model_path)
            if cache_key != last_ocr_model_name or ocr_model is None:
                logger.info(f"Loading model: {model_name}")
                ocr_model = model_registry.load_recognizer(model_path, device=selected_device)
                last_ocr_model_name = cache_key

        logger.info("Image processing...")
        image = PILImage.open(image_file)
        # TrOCR was trained on colour line crops, so it reads the page in its
        # original colours; kraken's recognizers want the grayscale version.
        color_image = image.convert("RGB") if use_trocr else None
        if image.mode != "L":
            image = image.convert("L")

        logger.info("Baseline segmentation...")
        if baseline_model is None:
            logger.warning("Baseline model was not loaded at startup. Attempting to load now...")
            path = MODEL_PATHS.get("blla.mlmodel")
            if path:
                try:
                    temp_model = vgsl.TorchVGSLModel.load_model(path)
                    
                    if temp_model is not None:
                        if hasattr(temp_model, 'to'):
                            converted = temp_model.to(device=selected_device)
                            baseline_model = converted if converted is not None else temp_model
                        else:
                            baseline_model = temp_model
                        logger.info(f"Baseline model loaded successfully on demand. Type: {type(baseline_model)}")
                    else:
                        raise ValueError("vgsl.TorchVGSLModel.load_model returned None")

                except Exception as e:
                    logger.error(f"Failed to load baseline model on demand: {e}")
                    return f"Failed to load baseline model: {e}", 500
            else:
                logger.error("Baseline model path not found! 'models/blla.mlmodel' is missing.")
                return "Baseline model path not found", 500

        if baseline_model is None:
            logger.error("Baseline model is not loaded! Please check if 'models/blla.mlmodel' exists.")
            return "Baseline model is not loaded", 500

        seg = blla.segment(image, model=baseline_model, device=selected_device)

        # Optionally re-sort lines so a centered title is followed by the
        # left column top-to-bottom, then the right column top-to-bottom.
        # This is a no-op when no confident two-column layout is detected.
        if enhanced_multi_column:
            page_width, page_height = image.size
            logger.info(
                "enhanced_multi_column: using geometric heuristic (multi_column_layout.py) "
                "on %d lines, page=%dx%d, column_gap_ratio=%s", len(seg.lines), page_width, page_height, column_gap_ratio,
            )
            seg.lines = reorder_lines_for_multi_column(seg.lines, page_width, page_height, column_gap_ratio=column_gap_ratio)

        # Filter lines based on width/edge proximity
        if ignore_edges:
            width, _ = image.size
            valid_lines = []
            for line in seg.lines:
                if not should_ignore_line(line, width, ignore_edges):
                    valid_lines.append(line)
            seg.lines = valid_lines

        lines = serialize_segmentation(seg.lines)

        # black_seg, red_seg = split_seg(seg, image) # Only if split_seg is defined

        logger.info("LINES:")
        logger.info(lines)

        logger.info("Recognition...")
        if use_trocr:
            predictions = trocr_recognizer.recognize(color_image, seg, model_name, device=selected_device)
        else:
            predictions = rpred.rpred(ocr_model, image, seg)
        line_texts = [str(record) for record in predictions if len(str(record)) > 2]
        line_texts = dehyphenate_line_texts(line_texts)
        transcribed_text = "".join(text + "\n" for text in line_texts)

        elapsed = time.time() - start_time
        logger.info(f"Transcription operation took {elapsed:.2f} seconds on device: {selected_device}")

        return {"text": transcribed_text, "lines": lines}



################################################################################################
################################################################################################
"""
hue selectivity is too narrow.

I can provide a hsv values for sample red and not red. So maybe some kind of distance calculation?

how_red = how_close_to_red_color - how_close_to_bg_color -how_close_to_black.


red color samples:
H: 17/365 
S: 73
V: 73

H: 20/365
S: 35
V: 91

H: 11/365
S: 77
V: 54

H: 11/365
S: 66
V: 73
"""




def rgb_to_hsl(rgb):
    """
    Convert an RGB image (NumPy array) to HSL.
    
    Args:
        rgb: NumPy array of shape (height, width, 3) with values in [0, 255].
    
    Returns:
        hsl: NumPy array of shape (height, width, 3) with H, S, L in [0, 1].
    """
    rgb = rgb.astype(float) / 255.0
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    
    cmax = np.max(rgb, axis=2)
    cmin = np.min(rgb, axis=2)
    delta = cmax - cmin
    
    l = (cmax + cmin) / 2.0
    
    s = np.zeros_like(l)
    mask = cmax != cmin
    s[mask] = delta[mask] / (1.0 - np.abs(2.0 * l[mask] - 1.0))
    s[~mask] = 0
    
    h = np.zeros_like(l)
    h[delta == 0] = 0  # Set hue to 0 where delta is 0 to avoid division by zero
    mask_r = (cmax == r) & (delta > 0)
    mask_g = (cmax == g) & (delta > 0)
    mask_b = (cmax == b) & (delta > 0)
    
    h[mask_r] = (60 * ((g - b) / delta))[mask_r] % 360
    h[mask_g] = (60 * ((b - r) / delta + 2))[mask_g]
    h[mask_b] = (60 * ((r - g) / delta + 4))[mask_b]
    
    h = h / 360.0
    return np.stack([h, s, l], axis=2)

def hsl_to_rgb(hsl):
    """
    Convert an HSL image (NumPy array) to RGB.
    
    Args:
        hsl: NumPy array of shape (height, width, 3) with H, S, L in [0, 1].
    
    Returns:
        rgb: NumPy array of shape (height, width, 3) with values in [0, 255].
    """
    h, s, l = hsl[:, :, 0], hsl[:, :, 1], hsl[:, :, 2]
    h = h * 360
    
    c = (1 - np.abs(2 * l - 1)) * s
    x = c * (1 - np.abs((h / 60) % 2 - 1))
    m = l - c / 2
    
    rgb = np.zeros_like(hsl)
    
    for i in range(h.shape[0]):
        for j in range(h.shape[1]):
            h_ij = h[i, j]
            c_ij = c[i, j]
            x_ij = x[i, j]
            m_ij = m[i, j]
            
            if 0 <= h_ij < 60:
                r, g, b = c_ij, x_ij, 0
            elif 60 <= h_ij < 120:
                r, g, b = x_ij, c_ij, 0
            elif 120 <= h_ij < 180:
                r, g, b = 0, c_ij, x_ij
            elif 180 <= h_ij < 240:
                r, g, b = 0, x_ij, c_ij
            elif 240 <= h_ij < 300:
                r, g, b = x_ij, 0, c_ij
            else:
                r, g, b = c_ij, 0, x_ij
                
            rgb[i, j] = np.array([r, g, b]) + m_ij
    
    return (rgb * 255).astype(np.uint8)


def ai_autofix_best_effort(text):
    """Run the AI autofix, returning `text` unchanged if it cannot run.

    This sits in the transcription path, so it must never be able to lose a
    page: if Ollama is down, times out, or answers with an error, we keep the
    text we already have rather than propagating the failure. An empty answer
    is also treated as a failure - some models reply with nothing when the
    page is mostly noise, and that would silently blank the transcription.
    """
    if not text or not text.strip():
        return text
    try:
        result = gpt_autofix(text, user_api_key, cache)
    except Exception:
        logger.exception("AI autofix raised; keeping find/replace result")
        return text
    if result.get("error"):
        logger.warning("AI autofix unavailable (%s); keeping find/replace result", result["error"])
        return text
    fixed = (result.get("text") or "").strip()
    if not fixed:
        logger.warning("AI autofix returned empty text; keeping find/replace result")
        return text
    return fixed


def transcribe_image_by_id(image_id, model_name, **kwargs):
    """Transcribe one page under the memory governor.

    Both the batch pool and the single-page route land here, so the admission
    limit is what actually bounds concurrent kraken work in this process.
    """
    with _page_admission.page(f"image {image_id}"):
        try:
            return _transcribe_image_by_id(image_id, model_name, **kwargs)
        finally:
            _page_admission.release_page_memory()


def _ensure_baseline_model():
    """Load the baseline (line) segmentation model if startup did not.
    Returns None on success, or an (error message, http status) tuple."""
    global baseline_model
    if baseline_model is None:
        logger.warning("Baseline model was not loaded at startup. Attempting to load now...")
        path = MODEL_PATHS.get("blla.mlmodel")
        if path:
            try:
                temp_model = vgsl.TorchVGSLModel.load_model(path)
                logger.info(f"Raw baseline model type: {type(temp_model)}")

                if temp_model is not None:
                    if hasattr(temp_model, 'to'):
                        converted_model = temp_model.to(device=selected_device)
                        # If .to() returns None (in-place modification), use temp_model
                        baseline_model = converted_model if converted_model is not None else temp_model
                    else:
                        baseline_model = temp_model

                    logger.info(f"Baseline model loaded successfully on demand. Final Type: {type(baseline_model)}")
                else:
                    raise ValueError("vgsl.TorchVGSLModel.load_model returned None")

            except Exception as e:
                logger.error(f"Failed to load baseline model on demand: {e}")
                return f"Failed to load baseline model: {e}", 500
        else:
            logger.error("Baseline model path not found! 'models/blla.mlmodel' is missing.")
            return "Baseline model path not found", 500

    if baseline_model is None:
        logger.error("Baseline model is not loaded! Please check if 'models/blla.mlmodel' exists.")
        return "Baseline model is not loaded", 500
    return None


def _transcribe_image_by_claude(image_id, model_name, user_id, add_page_break, persist=True, plain=False):
    """Whole-page transcription through the Anthropic API.

    No segmentation, colour split or line recognition happens here: Claude sees
    the page and returns the finished text with <red>/<func>/<subrub> tags, so
    ignore_edges, red_threshold and the column options do not apply. Neither do
    the find/replace and AI-correct passes: their rules target kraken's
    line-recognition errors and would only second-guess Claude's reading.
    Returns the same shapes as _transcribe_image_by_id (a dict, or an
    (error, status) tuple).
    """
    image_record = Image.query.get_or_404(image_id)
    image_path = image_record.original
    if not os.path.exists(image_path):
        logger.error(f"Image file not found at {image_path}")
        return f"Image file not found at {image_path}", 404
    if user_id is None:
        return "Claude transcription needs a user to take the API key from", 400
    try:
        transcribed_text = claude_transcriber.transcribe_page(image_path, model_name, user_id, plain=plain)
    except claude_transcriber.ClaudeError as e:
        logger.error("Claude transcription of image %s failed: %s", image_id, e)
        return str(e), e.status

    if add_page_break:
        transcribed_text += "⏎"
    if not persist:
        return {"text": transcribed_text, "lines": []}

    final_text = transcribed_text.strip()
    image_record.auto_transcribed_text = final_text
    image_record.model_name = model_name
    image_record.auto_transcribed_at = _datetime.utcnow()
    if not image_record.human_edited:
        image_record.transcribed_text = final_text
    db.session.commit()
    _layout_after_transcription(image_record)
    return {"text": transcribed_text, "lines": []}


def _transcribe_image_by_id(image_id, model_name, ignore_edges=False, add_page_break=False, red_threshold=5.0, enhanced_multi_column=False, column_gap_ratio=0.045, autofix_errors=True, ai_correct=False, user_id=None, persist=True, plain=False):
    """Transcribe one page. persist=False only returns the text and leaves the
    page's stored transcription alone (the model comparison runs that way);
    plain=True asks Claude for the untagged reference text."""
    global baseline_model, last_ocr_model_name, ocr_model, selected_device
    if claude_transcriber.is_claude_model(model_name):
        return _transcribe_image_by_claude(image_id, model_name, user_id, add_page_break, persist, plain)
    # See transcribe_image: a TrOCR model replaces only the recognizer, so
    # everything below (segmentation, colour split, autofix) is unchanged.
    use_trocr = trocr_recognizer.is_trocr_model(model_name)
    if use_trocr:
        if not trocr_recognizer.trocr_available():
            logger.error("TrOCR model %s requested but transformers is not installed", model_name)
            return "TrOCR support requires the 'transformers' package", 500
    else:
        model_path = resolve_model_path(model_name)
        if not model_path:
            logger.error(f"Model not found: {model_name}")
            return "Model not found", 400

    image_record = Image.query.get_or_404(image_id)
    image_path = image_record.original
    if not os.path.exists(image_path):
        logger.error(f"Image file not found at {image_path}")
        return f"Image file not found at {image_path}", 404

    with _ocr_model_lock:
        if use_trocr:
            # Loading is cached and serialised inside trocr_recognizer; doing
            # it here keeps the first page of a batch from loading it twice.
            trocr_recognizer.load_model(model_name, device=selected_device)
        elif model_registry.model_cache_key(model_name, model_path) != last_ocr_model_name or ocr_model is None:
            logger.info(f"Loading model: {model_name}")
            ocr_model = model_registry.load_recognizer(model_path, device=selected_device)
            last_ocr_model_name = model_registry.model_cache_key(model_name, model_path)

    logger.info("Image processing...")
    # Load color image for cropping and analysis
    color_image = PILImage.open(image_path)
    # Load grayscale image for OCR
    ocr_image = PILImage.open(image_path)
    if ocr_image.mode != "L":
        ocr_image = ocr_image.convert("L")

    logger.info("Baseline segmentation...")
    model_error = _ensure_baseline_model()
    if model_error:
        return model_error

    seg = blla.segment(ocr_image, model=baseline_model, device=selected_device, text_direction='horizontal-tb')

    # Optionally re-sort lines into a sensible reading order for multi-
    # column pages (title/subtitle, then each column top-to-bottom). blla
    # tends to interleave column lines when a title or a marginalia strip
    # confuses its own column-detection heuristics.
    #
    # Preferred path: run LayoutParser on the page to actually detect the
    # title/column/figure regions and use those (see
    # layout_parser_preprocessing.py) - this is the only approach that can
    # correctly keep a column's reading order intact when an inline
    # illustration splits it into a "before" and "after" piece, since it
    # sees the illustration as a region even though kraken never produces
    # OCR lines over it.
    #
    # Fallback path: if layoutparser (or its model) isn't installed/usable,
    # fall back to the purely geometric line-based heuristic in
    # multi_column_layout.py, which needs no extra dependencies.
    if enhanced_multi_column:
        independently_segmented = segment_detected_columns_independently(
            ocr_image, seg.lines, column_gap_ratio
        )
        if independently_segmented is not None:
            seg.lines = independently_segmented
        else:
            reordered_lines = None
        if independently_segmented is None and not layout_parser_preprocessing.ENABLE_LAYOUTPARSER:
            logger.info(
                "enhanced_multi_column: LayoutParser is disabled by default "
                "(set RITUS_ENABLE_LAYOUTPARSER=1 to opt in) - using geometric "
                "fallback (multi_column_layout.py) on %d lines", len(seg.lines),
            )
        elif independently_segmented is None and not layout_parser_preprocessing.LAYOUTPARSER_AVAILABLE:
            logger.info(
                "enhanced_multi_column: layoutparser not importable in this "
                "environment (import_error=%r) - using geometric fallback "
                "(multi_column_layout.py) on %d lines",
                layout_parser_preprocessing._import_error, len(seg.lines),
            )
        try:
            if independently_segmented is not None:
                raise RuntimeError("independent column segmentation already used")
            reordered_lines = layout_parser_preprocessing.reorder_lines_using_layout_parser(
                seg.lines, color_image
            )
        except RuntimeError:
            reordered_lines = seg.lines
        except Exception:
            logger.exception("LayoutParser-based reordering raised unexpectedly")
            reordered_lines = None

        if reordered_lines is not None:
            if independently_segmented is not None:
                logger.info(
                    "enhanced_multi_column: used independent body-column segmentation "
                    "on %d lines", len(seg.lines),
                )
            else:
                logger.info(
                    "enhanced_multi_column: used LayoutParser-based reordering "
                    "(layout_parser_preprocessing.py) on %d lines", len(seg.lines),
                )
            seg.lines = reordered_lines
        else:
            if layout_parser_preprocessing.ENABLE_LAYOUTPARSER and layout_parser_preprocessing.LAYOUTPARSER_AVAILABLE:
                logger.info(
                    "enhanced_multi_column: LayoutParser returned no usable "
                    "result (model unavailable, or fewer than 2 regions "
                    "detected) - using geometric fallback (multi_column_layout.py) "
                    "on %d lines", len(seg.lines),
                )
            page_width, page_height = ocr_image.size
            seg.lines = reorder_lines_for_multi_column(seg.lines, page_width, page_height, column_gap_ratio=column_gap_ratio)

    # Filter lines based on width/edge proximity
    if ignore_edges:
        width, _ = ocr_image.size
        valid_lines = []
        for line in seg.lines:
            if not should_ignore_line(line, width, ignore_edges):
                valid_lines.append(line)
        seg.lines = valid_lines


    transcribed_text = ""
    new_lines = []
    original_lines = seg.lines
    if not original_lines:
        logger.info("No lines detected in image")
        return "", 200

    previous_color = None  # Track color of previous non-whitespace record
    buffered_text = []     # Buffer for accumulating text of the same color
    pending_hyphen = None  # Word fragment left by a genuine line-wrap hyphen

    # Colour splitting looks only at the page image, so every line can be cut
    # into its red/black pieces before any recognition happens. That ordering
    # is what lets a TrOCR model see the whole page in batches (its decoder is
    # autoregressive, so one generate() call per line is far more expensive
    # than one call per batch); kraken still recognises line by line below.
    split_lines_per_line = []
    for i, line in enumerate(original_lines):
        logger.info(f"Processing line {i + 1}")
        logger.info(f"Baseline: {line.baseline}")
        logger.info(f"Boundary: {line.boundary}")

        # Split line by color and get new line segments
        try:
             split_lines = split_line_boundary_by_color(color_image, line, i, window_size=80, red_threshold=red_threshold)
        except Exception as e:
             logger.error(f"Failed to split line {i+1}: {e}")
             split_lines = [line]
        split_lines_per_line.append(split_lines)

    # (original line index, split line) in reading order - the order the text
    # is assembled in below.
    flat_lines = [(i, split_line)
                  for i, split_lines in enumerate(split_lines_per_line)
                  for split_line in split_lines]

    trocr_texts = None
    if use_trocr:
        seg.lines = [split_line for _i, split_line in flat_lines]
        logger.info(f"Recognition of {len(seg.lines)} line segments with {model_name}...")
        trocr_texts = trocr_recognizer.recognize(
            color_image, seg, model_name, device=selected_device
        )

    # Lines that produced no text at all are dropped rather than reported as
    # empty. blla regularly finds "lines" over decorated initials, woodcuts and
    # pen flourishes - portrait-shaped blobs of a few dozen pixels with nothing
    # to read in them. A recognizer that returns nothing for such a blob is
    # right, and the honest response is to drop the line, not to make something
    # up: forcing an answer out of those crops only ever yields invented words.
    recognized_lines = []

    for flat_index, (i, split_line) in enumerate(flat_lines):
        line_color = getattr(split_line, 'color', 'black')
        logger.info(f"Recognition for line {i + 1}, color {line_color}...")
        line_had_text = False
        try:
            if use_trocr:
                predictions = [trocr_texts[flat_index]]
            else:
                seg.lines = [split_line]
                predictions = rpred.rpred(ocr_model, ocr_image, seg)
            for record in predictions:
                record_text = str(record).strip()
                if pending_hyphen is not None:
                    record_text = pending_hyphen + record_text
                    pending_hyphen = None
                # Skip if record is empty or contains only non-letter characters
                if not record_text or not re.search(r'[a-zA-Z]', record_text):
                    logger.debug(f"Skipping record for line {i + 1}, color {line_color}: '{record_text}' (empty or non-letter)")
                    continue
                line_had_text = True
                if record_text.endswith(LINE_WRAP_HYPHEN):
                    # A genuine end-of-line word-wrap - hold this fragment
                    # back and glue it onto the next line's text instead
                    # of emitting the print-layout hyphen mark.
                    pending_hyphen = record_text[:-1]
                    continue

                current_color = line_color.upper()
                if current_color == "RED":
                    if previous_color == "RED":
                        # Append to buffered text without closing/opening tags
                        buffered_text.append(record_text)
                    else:
                        # Close previous red text if open, start new red text
                        if buffered_text and previous_color == "RED":
                            transcribed_text += " ".join(buffered_text) + "</red> "
                            buffered_text = []
                        elif buffered_text:
                            transcribed_text += " ".join(buffered_text) + " "
                            buffered_text = []
                        buffered_text.append(record_text)
                        if not transcribed_text.endswith("<red> "):
                            transcribed_text += "<red> "
                else:  # BLACK (default)
                    if buffered_text and previous_color == "RED":
                        # Close red text and append buffered text
                        transcribed_text += " ".join(buffered_text) + "</red> "
                        buffered_text = []
                    elif buffered_text:
                        # Append buffered black text
                        transcribed_text += " ".join(buffered_text) + " "
                        buffered_text = []
                    buffered_text.append(record_text)

                previous_color = current_color
                logger.info(f"Detected text ({current_color}): '{record_text}'")
        except Exception as e:
            logger.error(f"OCR failed for line {i + 1}, color {line_color}: {str(e)}")

        if line_had_text:
            recognized_lines.append(split_line)
        else:
            logger.info(f"Dropping line {i + 1} ({line_color}): no text recognized")

    new_lines = recognized_lines

    if pending_hyphen is not None:
        # Nothing followed the last line-wrap hyphen (e.g. end of page) -
        # emit the fragment rather than silently dropping it.
        buffered_text.append(pending_hyphen)

    # Append any remaining buffered text
    if buffered_text:
        if previous_color == "RED":
            transcribed_text += " ".join(buffered_text) + "</red>"
        else:
            transcribed_text += " ".join(buffered_text)

    logger.info(f"Total transcribed text: '{transcribed_text}'")

    # The two corrections are independently switchable, but asking for the AI
    # pass implies the find/replace: it is cheap and deterministic, and doing
    # it first means the model only has to judge the errors that actually need
    # context instead of the ones the TSV already covers.
    if autofix_errors or ai_correct:
        transcribed_text = apply_autofix(transcribed_text)

    if ai_correct:
        transcribed_text = ai_autofix_best_effort(transcribed_text)

    if add_page_break:
        transcribed_text += "⏎"
    if not persist:
        return {"text": transcribed_text, "lines": new_lines}

    final_text = transcribed_text.strip()
    image_record.auto_transcribed_text = final_text
    image_record.model_name = model_name
    image_record.auto_transcribed_at = _datetime.utcnow()
    # Automatic transcription (single page, batch, override, ...) never
    # overwrites a page a human has edited - only the explicit "overwrite
    # with automatic transcription" action may do that. A page that has
    # never been touched by a human keeps behaving as before: every rerun
    # refreshes transcribed_text too.
    if not image_record.human_edited:
        image_record.transcribed_text = final_text
    db.session.commit()
    # Side effect: the page's layout (columns, lines, ruling) is stored too
    _layout_after_transcription(image_record)

    return {"text": transcribed_text, "lines": new_lines}


# Authentication middleware
def get_current_user():
    current_user_id = get_jwt_identity()
    # Handle admin user (not in database)
    if current_user_id == "admin":
        return type('AdminUser', (), {
            'id': 'admin',
            'username': 'admin',
            'is_admin': True
        })()
    # Handle regular users
    current_user = User.query.get(int(current_user_id))
    return current_user

def check_project_access(project_id, user=None):
    """Check if user has access to the project (owner or shared)"""
    if user is None:
        user = get_current_user()
        if not user:
            return False
    project = Project.query.get_or_404(project_id)
    if project.owner_id == user.id:
        return True
    sharing = ProjectSharing.query.filter_by(project_id=project_id, user_id=user.id).first()
    return sharing is not None

# Authentication routes
@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json()
    username = data.get("username")
    password = data.get("password")

    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    # Check admin credentials and get admin user from database
    if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
        admin_user = User.query.filter_by(username=ADMIN_USERNAME).first()
        if admin_user:
            access_token = create_access_token(identity=str(admin_user.id))
            return jsonify({"access_token": access_token, "user": {"id": admin_user.id, "username": admin_user.username, "is_admin": admin_user.is_admin}})

    # Check regular user
    user = User.query.filter_by(username=username).first()
    if user and user.check_password(password):
        access_token = create_access_token(identity=str(user.id))
        return jsonify({"access_token": access_token, "user": {"id": user.id, "username": user.username, "is_admin": user.is_admin}})

    return jsonify({"error": "Invalid credentials"}), 401

@app.route("/api/users", methods=["GET"])
@jwt_required()
def get_users():
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    users = User.query.all()
    result = [{"id": u.id, "username": u.username} for u in users if u.id != current_user.id]
    return jsonify(result)

@app.route("/api/users", methods=["POST"])
@jwt_required()
def create_user():
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403

    data = request.get_json()
    username = data.get("username")
    password = data.get("password")
    is_admin = data.get("is_admin", False)

    if not username or not password:
        return jsonify({"error": "Username and password required"}), 400

    if User.query.filter_by(username=username).first():
        return jsonify({"error": "Username already exists"}), 400

    user = User(username=username, is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()

    return jsonify({"id": user.id, "username": user.username, "is_admin": user.is_admin}), 201

@app.route("/api/users/<int:user_id>", methods=["PUT"])
@jwt_required()
def update_user(user_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not current_user.is_admin and current_user.id != user_id:
        return jsonify({"error": "Access denied"}), 403

    user = User.query.get_or_404(user_id)
    data = request.get_json()

    if "password" in data:
        user.set_password(data["password"])

    if current_user.is_admin and "is_admin" in data:
        user.is_admin = data["is_admin"]

    db.session.commit()
    return jsonify({"id": user.id, "username": user.username, "is_admin": user.is_admin})

@app.route("/api/users/<int:user_id>", methods=["DELETE"])
@jwt_required()
def delete_user(user_id):
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403

    user = User.query.get_or_404(user_id)
    
    # Manually delete all projects owned by this user first
    # This ensures cascade deletion of images and other related data
    owned_projects = Project.query.filter_by(owner_id=user_id).all()
    for project in owned_projects:
        # Delete project folder and all files
        project_folder = os.path.join(app.config["UPLOAD_FOLDER"], f"project_{project.id}")
        if os.path.exists(project_folder):
            import shutil
            shutil.rmtree(project_folder)
        db.session.delete(project)
    
    # SQLite does not enforce ON DELETE CASCADE here, so remove the user's
    # Claude key (with its shares and usage log) and the shares they received.
    own_key = ClaudeKey.query.filter_by(owner_id=user_id).first()
    if own_key:
        ClaudeUsage.query.filter_by(key_id=own_key.id).delete()
        ClaudeKeyShare.query.filter_by(key_id=own_key.id).delete()
        db.session.delete(own_key)
    ClaudeKeyShare.query.filter_by(user_id=user_id).delete()

    # Delete the user (this will also delete any remaining relationships via cascade)
    db.session.delete(user)
    db.session.commit()
    logger.info(f"Deleted user {user.username} and all their projects by admin {current_user.username}")
    return jsonify({"message": "User deleted"})

@app.route("/api/users/<int:user_id>/projects/<int:project_id>/share", methods=["POST"])
@jwt_required()
def share_project(user_id, project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    project = Project.query.get_or_404(project_id)
    if project.owner_id != current_user.id:
        return jsonify({"error": "Only project owner can share"}), 403

    user = User.query.get_or_404(user_id)

    # Check if already shared
    existing = ProjectSharing.query.filter_by(project_id=project_id, user_id=user_id).first()
    if existing:
        return jsonify({"error": "Project already shared with this user"}), 400

    sharing = ProjectSharing(project_id=project_id, user_id=user_id)
    db.session.add(sharing)
    db.session.commit()

    return jsonify({"message": "Project shared successfully"})

@app.route("/api/projects/<int:project_id>/shared_users", methods=["GET"])
@jwt_required()
def get_shared_users(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    project = Project.query.get_or_404(project_id)
    if project.owner_id != current_user.id:
        return jsonify({"error": "Only project owner can view shares"}), 403

    try:
        shared_users = User.query.join(ProjectSharing).filter(ProjectSharing.project_id == project_id).all()
        result = [{"id": u.id, "username": u.username} for u in shared_users]
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_shared_users for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/shares", methods=["POST"])
@jwt_required()
def update_project_shares(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    project = Project.query.get_or_404(project_id)
    if project.owner_id != current_user.id:
        return jsonify({"error": "Only project owner can update shares"}), 403

    data = request.get_json()
    new_user_ids = set(data.get("user_ids", []))

    try:
        # Get current shared user IDs
        current_sharings = ProjectSharing.query.filter_by(project_id=project_id).all()
        current_user_ids = set(s.user_id for s in current_sharings)

        # Users to add
        to_add = new_user_ids - current_user_ids
        # Users to remove
        to_remove = current_user_ids - new_user_ids

        # Remove old shares
        for user_id in to_remove:
            sharing = ProjectSharing.query.filter_by(project_id=project_id, user_id=user_id).first()
            if sharing:
                db.session.delete(sharing)

        # Add new shares
        for user_id in to_add:
            user = User.query.get(user_id)
            if user and user.id != current_user.id:  # Don't share with self
                sharing = ProjectSharing(project_id=project_id, user_id=user_id)
                db.session.add(sharing)

        db.session.commit()
        return jsonify({"message": "Project shares updated"})
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error in update_project_shares for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500


# Debug route
@app.route("/api/debug/batch-processing")
def debug_batch_processing():
    try:
        count = BatchProcessing.query.count()
        return jsonify({"status": "success", "batch_processing_count": count})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


# ---------------------------------------------------------------------------
# Domain Config Routes (admin-only)
# ---------------------------------------------------------------------------

@app.route("/api/domain-config", methods=["GET"])
@jwt_required()
def get_domain_config():
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403
    return jsonify(_load_domain_config())


@app.route("/api/domain-config", methods=["PUT"])
@jwt_required()
def save_domain_config():
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    config_path = os.path.join(os.path.dirname(__file__), "domain_config.json")
    try:
        with open(config_path, "w") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        return jsonify({"error": f"Failed to save config: {e}"}), 500
    return jsonify({"message": "Domain config saved"})

def _launch_batch_process(batch_process_id, project_id, similarity_threshold, method):
    """Run a Process Table analysis in a daemon thread."""
    def run_batch_process():
        with app.app_context():
            logger.info("Inside app context, checking BatchProcessing")
            try:
                batch_process_project(project_id, similarity_threshold, method=method)
                # End the worker's transaction first, so this reads the row
                # as the cancel endpoint (a different session) left it.
                db.session.commit()
                batch_process = db.session.get(BatchProcessing, batch_process_id)
                if batch_process:
                    db.session.refresh(batch_process)
                if batch_process and batch_process.status == "running":
                    # Still running means it ran to the end; a cancel or a
                    # failure has already put its own status on the row and
                    # must not be overwritten with "completed" here.
                    batch_process.status = "completed"
                    db.session.commit()
                    logger.info(f"Batch process completed for project ID {project_id}")
                elif batch_process:
                    logger.info(
                        f"Batch process for project ID {project_id} ended with "
                        f"status '{batch_process.status}'"
                    )
            except Exception as e:
                logger.error(f"Batch process failed for project {project_id}: {str(e)}")
                batch_process = db.session.get(BatchProcessing, batch_process_id)
                if batch_process:
                    batch_process.status = "failed"
                    batch_process.error_message = str(e)
                    db.session.commit()

    Thread(target=run_batch_process, daemon=True).start()


# Batch Processing Routes
@app.route("/api/projects/<int:project_id>/batch-process", methods=["POST"])
def start_batch_process(project_id):
    logger.info(f"POST /api/projects/{project_id}/batch-process registered")
    try:
        project = Project.query.get_or_404(project_id)
        data = request.json
        similarity_threshold = data.get("similarity_threshold", 75.0)
        if not isinstance(similarity_threshold, (int, float)) or similarity_threshold < 1 or similarity_threshold > 100:
            logger.error(f"Invalid similarity threshold: {similarity_threshold}")
            return jsonify({"error": "Invalid similarity threshold (must be between 1 and 100)"}), 400

        # Matching method: "ngram" (default) or "legacy". Stored on the row so
        # a run interrupted by a server restart can be restarted identically.
        method = data.get("method", batch_analysis.DEFAULT_METHOD)
        if method not in (batch_analysis.METHOD_NGRAM, batch_analysis.METHOD_LEGACY):
            logger.error(f"Invalid matching method: {method}")
            return jsonify({"error": "Invalid matching method (must be 'ngram' or 'legacy')"}), 400

        # Delete any existing batch process for this project
        BatchProcessing.query.filter_by(project_id=project_id).delete()
        db.session.commit()

        # Create new batch process
        batch_process = BatchProcessing(
            project_id=project_id,
            status="running",
            similarity_threshold=similarity_threshold,
            method=method,
        )
        db.session.add(batch_process)
        db.session.commit()

        logger.info(f"Starting batch process for project ID {project_id}")
        _launch_batch_process(batch_process.id, project_id, similarity_threshold, method)
        return jsonify({
            "message": "Batch process started",
            "process_id": batch_process.id,
            "status": batch_process.status,
            "progress": batch_process.progress
        })
    except Exception as e:
        logger.error(f"Error in start_batch_process for project ID {project_id}: {str(e)}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/projects/<int:project_id>/batch-process", methods=["GET"])
def get_batch_process_status(project_id):
    try:
        batch_process = BatchProcessing.query.filter_by(project_id=project_id).first()
        if not batch_process:
            return jsonify({"status": "none", "progress": 0})
        result = {
            "process_id": batch_process.id,
            "status": batch_process.status,
            "progress": batch_process.progress,
            "total_rows": batch_process.total_rows,
            "processed_rows": batch_process.processed_rows,
            "similarity_threshold": batch_process.similarity_threshold,
            "error_message": batch_process.error_message
        }
        logger.info(f"Retrieved batch process status for project ID {project_id}")
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_batch_process_status for project ID {project_id}: {str(e)}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/projects/<int:project_id>/batch-process", methods=["DELETE"])
def cancel_batch_process(project_id):
    try:
        batch_process = BatchProcessing.query.filter_by(project_id=project_id).first()
        if not batch_process:
            return jsonify({"message": "No active batch process"}), 404
        batch_process.status = "canceled"
        db.session.commit()
        logger.info(f"Canceled batch process for project ID {project_id}")
        return jsonify({"message": "Batch process canceled"})
    except Exception as e:
        logger.error(f"Error in cancel_batch_process for project ID {project_id}: {str(e)}")
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# IIIF Background Download Routes
# ---------------------------------------------------------------------------

@app.route("/api/projects/<int:project_id>/page-list", methods=["PUT"])
@jwt_required()
def set_project_page_list(project_id):
    """Give a project a plain list of page-image URLs to download (used by the
    Cantus import, whose page images are not served over IIIF). The list is kept
    as a small manifest on disk and the project gets a pages://<host>/<id> URL,
    so POST .../iiif-download then downloads it like any other IIIF project
    (queued per image host, paced by domain_config.json, resumable)."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    project = Project.query.get_or_404(project_id)
    if project.owner_id != current_user.id:
        return jsonify({"error": "Only project owner can set the page list"}), 403

    pages = (request.get_json(silent=True) or {}).get("pages")
    if not isinstance(pages, list) or not pages:
        return jsonify({"error": "pages must be a non-empty list"}), 400
    clean = []
    for p in pages:
        url = str((p or {}).get("url", "")).strip()
        if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
            return jsonify({"error": f"Invalid page URL: {url[:200]}"}), 400
        clean.append({"label": str(p.get("label") or "page"), "url": url, "text": str(p.get("text") or "")})

    path = local_manifest_path(app.config["UPLOAD_FOLDER"], project_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(build_local_manifest(clean), f, ensure_ascii=False)
    # Optional page texts, applied to the images as they are downloaded.
    texts = {str(i): p["text"] for i, p in enumerate(clean, start=1) if p["text"]}
    texts_path = local_texts_path(app.config["UPLOAD_FOLDER"], project_id)
    if texts:
        with open(texts_path, "w", encoding="utf-8") as f:
            json.dump(texts, f, ensure_ascii=False)
    elif os.path.exists(texts_path):
        os.remove(texts_path)

    host = urlparse(clean[0]["url"]).netloc.lower()
    project.type = "iiif"
    project.iiif_url = f"{LOCAL_MANIFEST_SCHEME}{host}/{project_id}"
    db.session.commit()
    logger.info(f"Project {project_id}: page list with {len(clean)} pages from {host}")
    return jsonify({"message": "Page list saved", "pages": len(clean), "iiif_url": project.iiif_url})


@app.route("/api/projects/<int:project_id>/iiif-download", methods=["POST"])
@jwt_required()
def start_iiif_download(project_id):
    """Start (or resume) a server-side IIIF background download."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    project = Project.query.get_or_404(project_id)
    if not project.iiif_url:
        return jsonify({"error": "Project has no IIIF URL"}), 400

    # Check for an already-running job for THIS project. As with transcription,
    # a row whose thread died with a previous process must not block a restart.
    existing_job = IiifDownloadJob.query.filter_by(project_id=project_id).first()
    if existing_job and existing_job.status in ACTIVE_IIIF_STATUSES:
        if _iiif_job_is_live(project_id):
            return jsonify({"error": "Download already running or waiting"}), 409
        logger.warning(
            "Project %s had a %s download job with no live worker - treating "
            "it as stale and starting a new one",
            project_id, existing_job.status,
        )

    body = request.get_json(silent=True) or {}
    confirm = body.get("confirm")  # "append" | "restart" | None

    # Count existing images
    image_count = Image.query.filter_by(project_id=project_id).count()

    # Determine start_page
    resumable = existing_job and existing_job.status in ("cancelled", STATUS_INTERRUPTED)
    if resumable and confirm is None:
        # Resume from where we left off – no conflict dialog needed.
        # An interrupted job (killed by a restart) resumes exactly like a
        # cancelled one; the pages already on disk are not re-fetched.
        start_page = (existing_job.current_page or 0) + 1
    elif image_count > 0 and confirm is None:
        # Images already present – ask front-end what to do
        return jsonify({
            "conflict": True,
            "image_count": image_count,
            "message": "Project already has images. Choose 'append' to add after them or 'restart' to start from page 1."
        }), 409
    elif confirm == "append" or (resumable and confirm == "append"):
        start_page = image_count + 1
    elif confirm == "restart":
        start_page = 1
    else:
        start_page = 1

    # Upsert the job record
    if existing_job:
        existing_job.current_page = start_page - 1
        existing_job.error_message = None
        job = existing_job
    else:
        job = IiifDownloadJob(project_id=project_id, start_page=start_page)
        db.session.add(job)

    job.start_page = start_page

    # Check if another project from the same domain is already downloading
    domain = _iiif_domain(project.iiif_url)
    if domain in _iiif_running_by_domain:
        job.status = "waiting"
        db.session.commit()
        logger.info(f"IIIF download for project {project_id} queued (domain {domain} busy)")
        return jsonify({"message": "Queued – waiting for same-domain download to finish", "start_page": start_page, "waiting": True}), 202

    job.status = "pending"
    db.session.commit()
    job_id = job.id

    _launch_iiif_thread(project_id, job_id, project.iiif_url, app.config["UPLOAD_FOLDER"], start_page)

    logger.info(f"Started IIIF background download for project {project_id} from page {start_page}")
    return jsonify({"message": "Download started", "start_page": start_page}), 202


@app.route("/api/projects/<int:project_id>/iiif-download", methods=["GET"])
@jwt_required()
def get_iiif_download_status(project_id):
    """Return current download job status."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    job = IiifDownloadJob.query.filter_by(project_id=project_id).first()
    if not job:
        return jsonify({"status": "none"})

    return jsonify({
        "status": job.status,
        "current_page": job.current_page,
        "total_pages": job.total_pages,
        "start_page": job.start_page,
        "auto_resume_count": job.auto_resume_count,
        "error_message": job.error_message,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    })


@app.route("/api/projects/<int:project_id>/iiif-download", methods=["DELETE"])
@jwt_required()
def cancel_iiif_download(project_id):
    """Request cancellation of a running/waiting IIIF download."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    reset = request.args.get("reset") == "true"

    stop_event = _iiif_stop_events.get(project_id)
    if stop_event:
        stop_event.set()
    _iiif_stop_events.pop(project_id, None)

    job = IiifDownloadJob.query.filter_by(project_id=project_id).first()
    if job:
        if reset:
            db.session.delete(job)
        elif job.status in ACTIVE_IIIF_STATUSES + (STATUS_INTERRUPTED,):
            if job.status == "waiting":
                # Not running yet – cancel immediately without touching domain registry
                job.status = "cancelled"
            else:
                job.status = "cancelled"
                # Clean up domain registry if this was the active download
                project = Project.query.get(project_id)
                if project and project.iiif_url:
                    domain = _iiif_domain(project.iiif_url)
                    if _iiif_running_by_domain.get(domain) == project_id:
                        _iiif_running_by_domain.pop(domain, None)
                        _promote_waiting_domain(domain)
        db.session.commit()

    return jsonify({"message": "Reset" if reset else "Cancellation requested"})


# ---------------------------------------------------------------------------
# Background Transcription Runner
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Per-project red-ink calibration
# ---------------------------------------------------------------------------

CALIBRATION_PAGES = 3
CALIBRATION_MAX_ATTEMPTS = 12
CALIBRATION_MIN_LINES = 3  # fewer lines than this = an illustration/blank card
DEFAULT_RED_MAX_PERCENT = 25.0


def _red_max_fraction():
    """Largest share of text allowed to be red, from the Settings page."""
    try:
        percent = float(_load_domain_config().get("red_max_fraction_percent", DEFAULT_RED_MAX_PERCENT))
    except (TypeError, ValueError):
        percent = DEFAULT_RED_MAX_PERCENT
    return max(1.0, min(100.0, percent)) / 100.0


def calibrate_red_sensitivity(project_id):
    """Pick a red-detection sensitivity for one manuscript.

    Segments a few random pages from the middle of the manuscript (the middle
    avoids covers, title pages and blank flyleaves), skipping cards without
    text, and lowers the sensitivity from the default until no more than the
    configured share of the text counts as red - rubrics are always the
    minority, so more than that means the ink itself is being picked up.

    Returns (sensitivity, details) or (None, reason) when no usable page was
    found; the caller then falls back to the default.
    """
    max_fraction = _red_max_fraction()
    with _ocr_model_lock:
        model_error = _ensure_baseline_model()
    if model_error:
        return None, model_error[0]

    images = Image.query.filter_by(project_id=project_id).order_by(Image.id.asc()).all()
    if not images:
        return None, "project has no images"
    n = len(images)
    lo, hi = n // 4, max(n // 4 + 1, (3 * n) // 4)
    middle = images[lo:hi]
    rest = [img for img in images if img not in middle]
    random.shuffle(middle)
    random.shuffle(rest)
    candidates = (middle + rest)[:CALIBRATION_MAX_ATTEMPTS]

    profiles = []
    used = []
    for img in candidates:
        if len(used) >= CALIBRATION_PAGES:
            break
        if not img.original or not os.path.exists(img.original):
            continue
        try:
            color_image = PILImage.open(img.original)
            gray = color_image.convert("L") if color_image.mode != "L" else color_image
            seg = blla.segment(gray, model=baseline_model, device=selected_device, text_direction='horizontal-tb')
            lines = [l for l in seg.lines if getattr(l, "boundary", None) and len(l.boundary) >= 3]
            if len(lines) < CALIBRATION_MIN_LINES:
                continue
            page_profiles = []
            for i, line in enumerate(lines):
                try:
                    page_profiles.append(line_redness_profile(color_image, line, i)[4])
                except Exception as e:
                    logger.debug("Calibration: skipping line %d of image %s: %s", i, img.id, e)
            if page_profiles:
                profiles.extend(page_profiles)
                used.append(img.id)
        except Exception as e:
            logger.warning("Calibration: image %s failed: %s", img.id, e)

    if not used:
        return None, "no page with text found"
    sensitivity, fraction = pick_red_sensitivity(profiles, max_fraction)
    logger.info(
        "Project %s red calibration: sensitivity %s%% (%.1f%% of text red, limit %.0f%%) from images %s",
        project_id, sensitivity, fraction * 100, max_fraction * 100, used,
    )
    return float(sensitivity), {"images": used, "red_fraction": fraction}


def resolve_red_threshold(project_id, fallback_threshold):
    """Red threshold for an "automatic" run on this project.

    A manual override always wins; otherwise the calibrated value is reused,
    and calibrated (then saved on the project) the first time it is needed.
    """
    project = Project.query.get(project_id)
    if project is None:
        return fallback_threshold
    if project.red_sensitivity is None:
        sensitivity, info = calibrate_red_sensitivity(project_id)
        if sensitivity is None:
            logger.info("Project %s red calibration skipped (%s); using the default", project_id, info)
            return red_sensitivity_to_threshold(DEFAULT_RED_SENSITIVITY)
        project.red_sensitivity = sensitivity
        project.red_sensitivity_source = "auto"
        db.session.commit()
    return red_sensitivity_to_threshold(project.red_sensitivity)


def run_batch_transcribe(
    project_id,
    job_id,
    model_name,
    mode,
    flask_app,
    stop_event,
    ignore_edges=False,
    range_from=None,
    range_to=None,
    add_page_break=False,
    red_threshold=5.0,
    enhanced_multi_column=False,
    column_gap_ratio=0.045,
    autofix_errors=True,
    ai_correct=False,
    resume_offset=0,
    red_auto=False,
    user_id=None,
    auto_eval=None,
):
    """
    Transcribe all images in a project in a background thread.

        model_name "auto": transcribe with the best model of the project's
            automatic model selection - run first if there is none yet
            (auto_eval holds its settings and the fallback model).

    Projects are serialised by _transcribe_lock: one project runs at a time,
    others wait in "pending" status. Within a project, images are processed
    in parallel using a ThreadPoolExecutor (transcription_workers in domain_config.json).

        mode:
            "skip"     – skip images that already have transcribed_text
            "continue" – start from the first image without transcribed_text
            "override" – re-transcribe every image regardless
            "range"    – re-transcribe only a selected inclusive page range

        resume_offset: how many pages a previous, interrupted run of this job
            had already finished. Only meaningful for "override" and "range",
            where the work list is the same every time and would otherwise be
            redone from page 1 after every restart. "skip" and "continue"
            recompute the list from what is already transcribed, so they resume
            by themselves and ignore this.
    """
    if NO_KRAKEN:
        with flask_app.app_context():
            j = BatchTranscribeJob.query.get(job_id)
            if j:
                j.status = "failed"
                j.error_message = "Transcription service disabled (--no-kraken)"
                db.session.commit()
        return

    def update_job(current, total, status, error=None):
        # If the project was restarted while this run was winding down, a newer
        # run owns the registry slot and the job row. A late write from this
        # run (typically the final "cancelled") must not clobber it - that is
        # what made "Stop All, then Start All again" land back on "cancelled".
        owner = _transcribe_stop_events.get(project_id)
        if owner is not None and owner is not stop_event:
            return
        with flask_app.app_context():
            j = BatchTranscribeJob.query.get(job_id)
            if j is None:
                return
            j.current_image = current
            j.total_images = total
            j.status = status
            if error:
                j.error_message = error
            db.session.commit()
        if status in ("completed", "failed", "cancelled"):
            if _transcribe_stop_events.get(project_id) is stop_event:
                _transcribe_stop_events.pop(project_id, None)

    # Sit in the queue as "pending" until the global lock is free
    update_job(0, 0, "pending")

    with _transcribe_lock:
        # Was cancelled while waiting in the queue
        if stop_event.is_set():
            update_job(0, 0, "cancelled")
            return

        _page_admission.log_state(f"start of transcription for project {project_id}")
        configured_workers = max(1, int(_load_domain_config().get("transcription_workers", 1)))
        workers = _page_admission.cap_workers(configured_workers)
        _page_admission.set_limit(workers)

        try:
            if model_name == AUTO_MODEL:
                with flask_app.app_context():
                    j = BatchTranscribeJob.query.get(job_id)
                    if j is not None:
                        j.status = "running"
                        j.error_message = None
                        db.session.commit()
                    model_name, how = _resolve_auto_model(project_id, auto_eval or {}, user_id, stop_event)
                    if stop_event.is_set():
                        update_job(0, 0, "cancelled")
                        return
                    j = BatchTranscribeJob.query.get(job_id)
                    if j is not None:
                        j.model_name = model_name
                        # Not an error: shown under the progress as "why this model".
                        j.error_message = f"Model chosen automatically: {model_name} - {how}"
                        db.session.commit()
                    logger.info("Project %s: automatic model choice %s (%s)", project_id, model_name, how)
            # Claude finds rubrics itself; calibrating red for it is wasted work.
            if red_auto and not claude_transcriber.is_claude_model(model_name):
                with flask_app.app_context():
                    try:
                        red_threshold = resolve_red_threshold(project_id, red_threshold)
                    except Exception as e:
                        logger.error("Red calibration failed for project %s: %s", project_id, e)
            with flask_app.app_context():
                images = Image.query.filter_by(project_id=project_id).order_by(Image.id.asc()).all()
                total = len(images)

                if mode == "skip":
                    to_process_ids = [img.id for img in images if not _page_done(img)]
                elif mode == "continue":
                    first_idx = next(
                        (i for i, img in enumerate(images) if not _page_done(img)),
                        len(images)
                    )
                    to_process_ids = [img.id for img in images[first_idx:]]
                elif mode == "range":
                    start_idx = max(0, (range_from or 1) - 1)
                    end_idx = min(total, range_to or total)
                    to_process_ids = [img.id for img in images[start_idx:end_idx]]
                else:  # override
                    to_process_ids = [img.id for img in images]

                # Drop what the interrupted run already did. Pages finish in
                # roughly list order but not exactly, because up to `workers`
                # of them are in flight at once; rewinding by that much is the
                # difference between re-transcribing a handful of pages and
                # silently leaving a hole in the manuscript.
                already_done = 0
                if resume_offset and mode in ("override", "range"):
                    already_done = max(0, min(len(to_process_ids),
                                              resume_offset - (workers - 1)))
                    to_process_ids = to_process_ids[already_done:]
                    logger.info(
                        "Project %s resumes %s mode at page %d of %d "
                        "(the interrupted run had finished %d)",
                        project_id, mode, already_done + 1,
                        already_done + len(to_process_ids), resume_offset,
                    )

                total = len(to_process_ids) + already_done

            # The progress counter this run starts from. Whether the next
            # restart sees progress is judged against this number, so it has to
            # be on the row before the first page is handed out.
            with flask_app.app_context():
                j = BatchTranscribeJob.query.get(job_id)
                if j is not None:
                    j.auto_resume_mark = already_done
                    db.session.commit()

            update_job(already_done, total, "running")

            completed_count = [already_done]
            count_lock = threading.Lock()
            # Set when the Claude key itself is the problem (rejected, out of
            # credit, not shared any more): every further page would fail the
            # same way and spend nothing useful, so the job stops and says why.
            fatal_error = []

            def process_image(image_id):
                if stop_event.is_set() or fatal_error:
                    return
                with flask_app.app_context():
                    try:
                        result = transcribe_image_by_id(
                            image_id,
                            model_name,
                            ignore_edges=ignore_edges,
                            add_page_break=add_page_break,
                            red_threshold=red_threshold,
                            enhanced_multi_column=enhanced_multi_column,
                            column_gap_ratio=column_gap_ratio,
                            autofix_errors=autofix_errors,
                            ai_correct=ai_correct,
                            user_id=user_id,
                        )
                        if isinstance(result, tuple):
                            logger.error(f"Transcription failed for image {image_id}: {result[0]}")
                            if claude_transcriber.is_claude_model(model_name) and result[1] in (401, 402, 403):
                                fatal_error.append(result[0])
                    except Exception as e:
                        logger.error(f"Error transcribing image {image_id}: {e}")
                with count_lock:
                    completed_count[0] += 1
                    cnt = completed_count[0]
                rss = process_rss_mb()
                available = available_memory_mb()
                if rss is not None and available is not None:
                    logger.info(
                        "Page %d/%d done (image %s): rss=%.0f MB, %.0f MB free",
                        cnt, total, image_id, rss, available,
                    )
                update_job(cnt, total, "running")

            with ThreadPoolExecutor(max_workers=workers) as executor:
                for iid in to_process_ids:
                    if stop_event.is_set():
                        break
                    executor.submit(process_image, iid)

            if fatal_error:
                update_job(completed_count[0], total, "failed", error=fatal_error[0])
            elif stop_event.is_set():
                update_job(completed_count[0], total, "cancelled")
            else:
                update_job(total, total, "completed")

        except Exception as e:
            logger.exception(f"Unexpected error in run_batch_transcribe: {e}")
            update_job(0, 0, "failed", error=str(e))


# ---------------------------------------------------------------------------
# Batch Transcription Routes
# ---------------------------------------------------------------------------

def _int_or(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _as_bool(value, default=False):
    """Coerce a JSON body field that may arrive as a bool or a string."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.lower() == "true"
    return bool(value)


def _parse_transcribe_options(body):
    """Validate a transcription request body.

    Returns (options_dict, None) on success or (None, (json, status)) on error.
    Validation happens before anything is written, so a bad request can no
    longer leave a project stuck in "pending" with no worker behind it.
    """
    mode = body.get("mode", "skip")
    if mode not in ("skip", "continue", "override", "range"):
        return None, (jsonify({"error": "mode must be skip, continue, override, or range"}), 400)

    range_from = body.get("range_from")
    range_to = body.get("range_to")
    if mode == "range":
        if range_from is None or range_to is None:
            return None, (jsonify({"error": "range_from and range_to are required for range mode"}), 400)
        try:
            range_from = int(range_from)
            range_to = int(range_to)
        except (TypeError, ValueError):
            return None, (jsonify({"error": "range_from and range_to must be integers"}), 400)
        if range_from < 1 or range_to < 1 or range_from > range_to:
            return None, (jsonify({"error": "Invalid page range"}), 400)

    try:
        red_threshold = float(body.get("red_threshold", 5.0))
    except (TypeError, ValueError):
        return None, (jsonify({"error": "red_threshold must be a number"}), 400)

    try:
        column_gap_ratio = float(body.get("column_gap_ratio", 0.045))
    except (TypeError, ValueError):
        return None, (jsonify({"error": "column_gap_ratio must be a number"}), 400)

    model_name = body.get("model_name", "Tridis_Medieval_EarlyModern.mlmodel")
    auto_eval = None
    if model_name == AUTO_MODEL:
        raw = body.get("auto_eval") or {}
        reference = raw.get("reference_model") or EVAL_DEFAULT_REFERENCE
        models = [m for m in (raw.get("models") or []) if m != reference and _eval_model_known(m)]
        fallback = raw.get("fallback_model") or "TrOCR_Manicule_2026_Latin_Medieval"
        if not claude_transcriber.is_claude_model(reference):
            return None, (jsonify({"error": "The reference model must be a Claude model"}), 400)
        if not models:
            return None, (jsonify({"error": "Choose at least one model to compare"}), 400)
        auto_eval = {
            "reference_model": reference,
            "models": models,
            "fallback_model": fallback,
            "reevaluate": _as_bool(raw.get("reevaluate"), False),
            # Settings of the local models in the comparison
            "autofix": _as_bool(raw.get("autofix"), True),
            "ignore_edges": _as_bool(raw.get("ignore_edges"), True),
            "fragment_max_pages": _int_or(raw.get("fragment_max_pages"), EVAL_FRAGMENT_MAX_PAGES),
        }

    return {
        "model_name": model_name,
        "auto_eval": auto_eval,
        "mode": mode,
        "range_from": range_from,
        "range_to": range_to,
        "ignore_edges": _as_bool(body.get("ignore_edges"), False),
        "add_page_break": _as_bool(body.get("add_page_break"), False),
        "red_threshold": max(0.0, min(1_000_000.0, red_threshold)),
        # True: ignore red_threshold and use the project's own level
        # (manual override, else calibrated from sample pages).
        "red_auto": _as_bool(body.get("red_auto"), False),
        "enhanced_multi_column": _as_bool(body.get("enhanced_multi_column"), False),
        "column_gap_ratio": max(0.015, min(0.165, column_gap_ratio)),
        "autofix_errors": _as_bool(body.get("autofix_errors"), True),
        "ai_correct": _as_bool(body.get("ai_correct"), False),
        # Whose Claude API key a Claude model transcribes with. Set by the
        # route, and kept in options_json so a resumed job uses the same one.
        "user_id": body.get("user_id"),
    }, None


def _claude_precheck(opts, user):
    """Refuse to start a Claude job the user has no API key for, and record
    whose key it is. Returns an error response, or None when fine."""
    opts["user_id"] = user.id
    # "auto" without a key still works: projects already compared use their
    # best model, the others the fallback model.
    if not claude_transcriber.is_claude_model(opts["model_name"]):
        return None
    key, _source = claude_transcriber.resolve_key(user.id)
    if key is None:
        return jsonify({"error": "No Claude API key available. Add yours in Settings, or ask a colleague to share theirs."}), 402
    return None


def _page_done(img):
    """Whether *img* already went through transcription. A page the model
    read as blank keeps empty text, so the timestamp counts too - otherwise
    skip/continue would redo it forever and its project never looks done."""
    return bool(img.transcribed_text) or img.auto_transcribed_at is not None


def _page_done_sql():
    """SQL form of _page_done, for counting in queries."""
    return db.or_(
        db.and_(Image.transcribed_text.isnot(None), Image.transcribed_text != ""),
        Image.auto_transcribed_at.isnot(None),
    )


def _launch_transcribe_job(project_id, opts, resume_offset=0, auto_resumed=False):
    """Upsert the job row and start its worker thread. Returns the job id.

    Caller must have validated access and checked for a live job first.

    auto_resumed marks a start that nobody asked for - the server came back up
    and picked the job off the floor. A start a user did ask for clears the
    resume counter, so a job that is stopped and started by hand always gets a
    full set of automatic retries again.
    """
    existing = BatchTranscribeJob.query.filter_by(project_id=project_id).first()
    if existing:
        job = existing
        job.status = "pending"
        job.current_image = 0
        job.total_images = 0
        job.model_name = opts["model_name"]
        job.mode = opts["mode"]
        job.error_message = None
    else:
        job = BatchTranscribeJob(
            project_id=project_id,
            status="pending",
            model_name=opts["model_name"],
            mode=opts["mode"],
        )
        db.session.add(job)
    # Remember every setting, not just model and mode: an automatic resume has
    # nobody to ask, and silently swapping a user's options for the defaults
    # would corrupt half a manuscript with settings they never chose.
    job.options_json = json.dumps(opts)
    if not auto_resumed:
        job.auto_resume_count = 0
    job.auto_resume_mark = 0
    db.session.commit()
    job_id = job.id

    stop_event = threading.Event()
    _transcribe_stop_events[project_id] = stop_event

    Thread(
        target=run_batch_transcribe,
        args=(
            project_id, job_id, opts["model_name"], opts["mode"], app, stop_event,
            opts["ignore_edges"], opts["range_from"], opts["range_to"],
            opts["add_page_break"], opts["red_threshold"],
            opts["enhanced_multi_column"], opts["column_gap_ratio"],
            opts["autofix_errors"], opts["ai_correct"], resume_offset,
            opts.get("red_auto", False), opts.get("user_id"), opts.get("auto_eval"),
        ),
        daemon=True,
    ).start()

    logger.info(
        "Started batch transcription for project %s (mode=%s, model=%s, "
        "ignore_edges=%s, add_page_break=%s, red_threshold=%s, range=%s-%s, "
        "enhanced_multi_column=%s, column_gap_ratio=%s, autofix_errors=%s, ai_correct=%s)",
        project_id, opts["mode"], opts["model_name"], opts["ignore_edges"],
        opts["add_page_break"], opts["red_threshold"], opts["range_from"],
        opts["range_to"], opts["enhanced_multi_column"], opts["column_gap_ratio"],
        opts["autofix_errors"], opts["ai_correct"],
    )
    return job_id


@app.route("/api/projects/<int:project_id>/batch-transcribe", methods=["POST"])
@jwt_required()
def start_batch_transcribe(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    if NO_KRAKEN:
        return jsonify({"error": "Transcription service is not available (Kraken OCR is disabled)"}), 503

    existing = BatchTranscribeJob.query.filter_by(project_id=project_id).first()
    if existing and existing.status in ACTIVE_TRANSCRIBE_STATUSES:
        # Only refuse when a thread in THIS process is really working on it.
        # A row left "running" by a dead process used to block every future
        # start, and no restart could clear it.
        if _transcribe_job_is_live(project_id):
            return jsonify({"error": "Transcription already running"}), 409
        logger.warning(
            "Project %s had a %s transcription job with no live worker - "
            "treating it as stale and starting a new one",
            project_id, existing.status,
        )

    opts, error = _parse_transcribe_options(request.get_json(silent=True) or {})
    if error:
        return error
    error = _claude_precheck(opts, current_user)
    if error:
        return error

    if opts["mode"] == "range":
        image_count = Image.query.filter_by(project_id=project_id).count()
        if image_count == 0:
            return jsonify({"error": "Project has no images"}), 400
        if opts["range_from"] > image_count or opts["range_to"] > image_count:
            return jsonify({"error": f"Page range must be within 1-{image_count}"}), 400

    job_id = _launch_transcribe_job(project_id, opts)
    return jsonify({"message": "Transcription started", "job_id": job_id}), 202


@app.route("/api/projects/<int:project_id>/batch-transcribe", methods=["GET"])
@jwt_required()
def get_batch_transcribe_status(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    job = BatchTranscribeJob.query.filter_by(project_id=project_id).first()
    if not job:
        return jsonify({"status": "none"})
    return jsonify({
        "status": job.status,
        "current_image": job.current_image,
        "total_images": job.total_images,
        "model_name": job.model_name,
        "mode": job.mode,
        "auto_resume_count": job.auto_resume_count,
        "error_message": job.error_message,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    })


@app.route("/api/projects/<int:project_id>/batch-transcribe", methods=["DELETE"])
@jwt_required()
def cancel_batch_transcribe(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    reset = request.args.get("reset") == "true"
    cancelled = _cancel_transcribe_job(project_id, reset=reset)
    return jsonify({
        "message": "Reset" if reset else "Cancellation requested",
        "cancelled": cancelled,
    })


def _cancel_transcribe_job(project_id, reset=False):
    """Signal a transcription job to stop and mark its row cancelled.

    Returns True when a job row was actually changed. Also clears rows left
    "interrupted" by a restart, so Stop All leaves nothing behind.
    """
    stop_event = _transcribe_stop_events.get(project_id)
    if stop_event:
        stop_event.set()
    _transcribe_stop_events.pop(project_id, None)

    job = BatchTranscribeJob.query.filter_by(project_id=project_id).first()
    if not job:
        return False
    if reset:
        db.session.delete(job)
        db.session.commit()
        return True
    if job.status in ACTIVE_TRANSCRIBE_STATUSES + (STATUS_INTERRUPTED,):
        job.status = "cancelled"
        db.session.commit()
        return True
    return False


def _cancel_iiif_job(project_id, reset=False):
    """Signal an IIIF download to stop and mark its row cancelled.

    Returns True when a job row was actually changed. Mirrors the per-project
    DELETE route, including releasing the domain slot so queued downloads for
    the same domain are not stranded.
    """
    stop_event = _iiif_stop_events.get(project_id)
    if stop_event:
        stop_event.set()
    _iiif_stop_events.pop(project_id, None)

    job = IiifDownloadJob.query.filter_by(project_id=project_id).first()
    if not job:
        return False
    if reset:
        db.session.delete(job)
        db.session.commit()
        return True
    if job.status in ACTIVE_IIIF_STATUSES + (STATUS_INTERRUPTED,):
        job.status = "cancelled"
        db.session.commit()
        project = Project.query.get(project_id)
        if project and project.iiif_url:
            domain = _iiif_domain(project.iiif_url)
            if _iiif_running_by_domain.get(domain) == project_id:
                _iiif_running_by_domain.pop(domain, None)
        return True
    return False


def _accessible_project_ids(user):
    """Every project the user owns or has had shared with them."""
    owned = [p.id for p in Project.query.filter_by(owner_id=user.id).all()]
    shared = [ps.project_id for ps in ProjectSharing.query.filter_by(user_id=user.id).all()]
    return owned, shared


# ---------------------------------------------------------------------------
# Bulk ("All Projects") Routes
# ---------------------------------------------------------------------------

@app.route("/api/batch-transcribe/all", methods=["POST"])
@jwt_required()
def start_batch_transcribe_all():
    """Start transcription for every owned project that has images.

    One request instead of one POST per project: the old front-end fired all of
    them in parallel, which hammered SQLite and made partial failures hard to
    read. Body takes the same options as the per-project route, plus:

        include_completed - when false (default for skip/continue), projects
                            whose pages are all transcribed are left alone.
                            "override" always includes them, since re-doing
                            finished manuscripts is the point of that mode.
        project_ids       - optional list limiting the run to these projects
                            (Transcribe Selected). Omitted means all owned.
    """
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if NO_KRAKEN:
        return jsonify({"error": "Transcription service is not available (Kraken OCR is disabled)"}), 503

    body = request.get_json(silent=True) or {}
    opts, error = _parse_transcribe_options(body)
    if error:
        return error
    if opts["mode"] == "range":
        return jsonify({"error": "range mode is per-project only"}), 400
    error = _claude_precheck(opts, current_user)
    if error:
        return error

    override = opts["mode"] == "override"
    include_completed = _as_bool(body.get("include_completed"), override)

    owned_ids, _shared = _accessible_project_ids(current_user)
    requested = body.get("project_ids")
    if requested is not None:
        try:
            wanted = {int(pid) for pid in requested}
        except (TypeError, ValueError):
            return jsonify({"error": "project_ids must be a list of ids"}), 400
        owned_ids = [pid for pid in owned_ids if pid in wanted]
    started, skipped = [], []

    for project_id in owned_ids:
        project = Project.query.get(project_id)
        image_count = Image.query.filter_by(project_id=project_id).count()
        name = project.name if project else str(project_id)

        if image_count == 0:
            skipped.append({"id": project_id, "name": name, "reason": "no images downloaded"})
            continue

        if _transcribe_job_is_live(project_id):
            skipped.append({"id": project_id, "name": name, "reason": "already transcribing"})
            continue

        if not include_completed:
            untranscribed = Image.query.filter(
                Image.project_id == project_id,
                db.not_(_page_done_sql()),
            ).count()
            if untranscribed == 0:
                skipped.append({"id": project_id, "name": name, "reason": "already fully transcribed"})
                continue

        try:
            _launch_transcribe_job(project_id, opts)
            started.append({"id": project_id, "name": name})
        except Exception as e:
            logger.exception("Failed to start transcription for project %s", project_id)
            skipped.append({"id": project_id, "name": name, "reason": str(e)})

    logger.info(
        "Transcribe All by %s: started %d, skipped %d (mode=%s, include_completed=%s)",
        current_user.username, len(started), len(skipped), opts["mode"], include_completed,
    )
    return jsonify({"started": started, "skipped": skipped}), 202


@app.route("/api/batch-transcribe/all", methods=["DELETE"])
@jwt_required()
def cancel_batch_transcribe_all():
    """Stop every transcription job the user can see. Backs the Stop All button."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    owned_ids, shared_ids = _accessible_project_ids(current_user)
    cancelled = [pid for pid in set(owned_ids) | set(shared_ids)
                 if _cancel_transcribe_job(pid)]
    _cancel_model_evaluations(list(set(owned_ids) | set(shared_ids)), current_user)

    logger.info("Stop All transcriptions by %s: cancelled %d job(s) %s",
                current_user.username, len(cancelled), cancelled)
    return jsonify({"cancelled": cancelled, "count": len(cancelled)})


@app.route("/api/iiif-download/all", methods=["DELETE"])
@jwt_required()
def cancel_iiif_download_all():
    """Stop every IIIF download the user can see. Backs the Stop All button."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    owned_ids, shared_ids = _accessible_project_ids(current_user)
    # Cancel everything before promoting anything, otherwise releasing a domain
    # slot would immediately start the next queued download we are about to stop.
    cancelled = [pid for pid in set(owned_ids) | set(shared_ids)
                 if _cancel_iiif_job(pid)]

    logger.info("Stop All downloads by %s: cancelled %d job(s) %s",
                current_user.username, len(cancelled), cancelled)
    return jsonify({"cancelled": cancelled, "count": len(cancelled)})


@app.route("/api/jobs/diagnostics", methods=["GET"])
@jwt_required()
def jobs_diagnostics():
    """Dump every background job row next to what this process is really running.

    Meant for debugging a stuck server without shell access: the `live` flag is
    the ground truth (does a worker thread exist here?) and a row that is
    "running"/"pending" with live=false is a tombstone from a dead process.
    """
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not getattr(current_user, "is_admin", False):
        return jsonify({"error": "Admin access required"}), 403

    def project_name(pid):
        p = Project.query.get(pid)
        return p.name if p else None

    transcribe_jobs = [{
        "project_id": j.project_id,
        "project_name": project_name(j.project_id),
        "status": j.status,
        "live": _transcribe_job_is_live(j.project_id),
        "current_image": j.current_image,
        "total_images": j.total_images,
        "model_name": j.model_name,
        "mode": j.mode,
        "auto_resume_count": j.auto_resume_count,
        "auto_resume_mark": j.auto_resume_mark,
        "error_message": j.error_message,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "updated_at": j.updated_at.isoformat() if j.updated_at else None,
    } for j in BatchTranscribeJob.query.order_by(BatchTranscribeJob.project_id).all()]

    download_jobs = [{
        "project_id": j.project_id,
        "project_name": project_name(j.project_id),
        "status": j.status,
        "live": _iiif_job_is_live(j.project_id),
        "current_page": j.current_page,
        "total_pages": j.total_pages,
        "start_page": j.start_page,
        "auto_resume_count": j.auto_resume_count,
        "auto_resume_mark": j.auto_resume_mark,
        "error_message": j.error_message,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "updated_at": j.updated_at.isoformat() if j.updated_at else None,
    } for j in IiifDownloadJob.query.order_by(IiifDownloadJob.project_id).all()]

    transcribe_lock_held = _transcribe_lock.locked()

    return jsonify({
        "server_started_at": SERVER_PROCESS_STARTED_AT.isoformat(),
        "pid": os.getpid(),
        "no_kraken": NO_KRAKEN,
        "thread_count": threading.active_count(),
        "transcribe_lock_held": transcribe_lock_held,
        "transcribe_workers": _load_domain_config().get("transcription_workers", 1),
        "auto_resume_enabled": _load_domain_config().get("auto_resume_interrupted_jobs", True),
        "max_auto_resumes": MAX_AUTO_RESUMES,
        "page_admission": _page_admission.snapshot(),
        "page_memory_budget_mb": _page_admission.page_memory_mb(),
        "memory_headroom_mb": _page_admission.headroom_mb(),
        "process_rss_mb": process_rss_mb(),
        "available_memory_mb": available_memory_mb(),
        "live_transcribe_project_ids": sorted(_transcribe_stop_events.keys()),
        "live_download_project_ids": sorted(_iiif_stop_events.keys()),
        "iiif_running_by_domain": dict(_iiif_running_by_domain),
        "transcribe_jobs": transcribe_jobs,
        "download_jobs": download_jobs,
    })


# ---------------------------------------------------------------------------
# Export Transcriptions Route
# ---------------------------------------------------------------------------

@app.route("/api/export/transcriptions", methods=["GET"])
@jwt_required()
def export_transcriptions():
    """
    Return all transcribed images across all projects the current user owns/shares,
    as a CSV file: project_name, image_name, transcribed_text
    """
    import csv
    import io

    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    owned_ids = [p.id for p in Project.query.filter_by(owner_id=current_user.id).all()]
    shared_ids = [ps.project_id for ps in ProjectSharing.query.filter_by(user_id=current_user.id).all()]
    project_ids = list(set(owned_ids + shared_ids))

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["project_id", "project_name", "image_name", "transcribed_text"])

    for pid in project_ids:
        project = Project.query.get(pid)
        images = Image.query.filter(
            Image.project_id == pid,
            Image.transcribed_text.isnot(None),
            Image.transcribed_text != ""
        ).order_by(Image.id.asc()).all()
        for img in images:
            writer.writerow([pid, project.name, img.name, img.transcribed_text])

    csv_bytes = output.getvalue().encode("utf-8-sig")  # BOM for Excel compatibility

    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=transcriptions.csv"},
    )


@app.route("/api/export/tables", methods=["GET"])
@jwt_required()
def export_project_tables():
    """
    Return the data tables saved on the server for every project the current
    user owns/shares, as one CSV file: project_id, project_name, then the
    table's own columns.

    The column set is not fixed here - a row's data is whatever JSON the table
    editor saved - so the header is the union of the keys, in the order they
    are first seen. Rows are written in the same order the table editor loads
    them, so a project's block of rows keeps the table's row order.
    """
    import csv
    import io

    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    owned_ids = [p.id for p in Project.query.filter_by(owner_id=current_user.id).all()]
    shared_ids = [ps.project_id for ps in ProjectSharing.query.filter_by(user_id=current_user.id).all()]
    project_ids = sorted(set(owned_ids + shared_ids))

    columns = []
    seen_columns = set()
    rows = []

    # Counted so an empty export says which of the two it was: the projects
    # really hold no table rows, or rows were read and then skipped.
    content_seen = 0
    skipped_unparsable = 0
    skipped_not_dict = 0
    projects_with_content = 0
    missing_projects = 0

    for pid in project_ids:
        project = Project.query.get(pid)
        if not project:
            missing_projects += 1
            continue
        contents = Content.query.filter_by(project_id=pid).all()
        if contents:
            projects_with_content += 1
        for content in contents:
            content_seen += 1
            try:
                data = json.loads(content.data)
            except (ValueError, TypeError):
                skipped_unparsable += 1
                logger.warning(f"Skipping unparsable content row {content.id} of project {pid}")
                continue
            if not isinstance(data, dict):
                skipped_not_dict += 1
                logger.warning(
                    f"Skipping content row {content.id} of project {pid}: "
                    f"stored data is {type(data).__name__}, not a JSON object"
                )
                continue
            for key in data:
                if key not in seen_columns:
                    seen_columns.add(key)
                    columns.append(key)
            rows.append((pid, project.name, data))

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["project_id", "project_name"] + columns)
    for pid, project_name, data in rows:
        writer.writerow([pid, project_name] + [data.get(col, "") for col in columns])

    logger.info(
        f"Exported {len(rows)} table row(s) from {projects_with_content} of "
        f"{len(project_ids)} project(s) for user {current_user.username} "
        f"({content_seen} content row(s) read, {skipped_unparsable} unparsable, "
        f"{skipped_not_dict} not a JSON object, {missing_projects} project(s) missing)"
    )

    csv_bytes = output.getvalue().encode("utf-8-sig")  # BOM for Excel compatibility

    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=project_tables.csv"},
    )


# Project Routes

def _project_stats(project_ids):
    """Per-project counts and models for many projects at once, using a few
    grouped queries instead of several queries per project (which made the
    list crawl at a few hundred projects). Returns {project_id: {...}}."""
    stats = {
        pid: {
            "image_count": 0,
            "transcribed_count": 0,
            "content_count": 0,
            "transcription_models": [],
        }
        for pid in project_ids
    }
    if not project_ids:
        return stats
    for pid, total, transcribed in (
        db.session.query(
            Image.project_id,
            db.func.count(Image.id),
            db.func.sum(db.case((_page_done_sql(), 1), else_=0)),
        )
        .filter(Image.project_id.in_(project_ids))
        .group_by(Image.project_id)
        .all()
    ):
        stats[pid]["image_count"] = total
        stats[pid]["transcribed_count"] = int(transcribed or 0)
    for pid, n in (
        db.session.query(Content.project_id, db.func.count(Content.id))
        .filter(Content.project_id.in_(project_ids))
        .group_by(Content.project_id)
        .all()
    ):
        stats[pid]["content_count"] = n
    # Which model(s) produced the transcription currently shown - requires
    # transcribed_text too, so a cleared project stops listing a model it no
    # longer displays.
    has_text = db.and_(Image.transcribed_text.isnot(None), Image.transcribed_text != "")
    for pid, model in (
        db.session.query(Image.project_id, Image.model_name)
        .filter(Image.project_id.in_(project_ids), Image.model_name.isnot(None), has_text)
        .distinct()
        .all()
    ):
        stats[pid]["transcription_models"].append(model)
    return stats


def format_project(p, current_user):
    """Shared summary shape for a project: counts, models in use, and the
    live job status, used by both the project list and a single project's
    detail page so they never drift apart."""
    return format_projects([p], current_user, with_stats=True)[0]


def format_projects(projects, current_user, with_stats=True):
    """Summaries for many projects with a constant number of queries.
    with_stats=False skips the expensive counts (served by /projects/stats)."""
    ids = [p.id for p in projects]
    thumbs = {}
    iiif_jobs = {}
    tx_jobs = {}
    shares = {}
    if ids:
        first_ids = (
            db.session.query(db.func.min(Image.id))
            .filter(Image.project_id.in_(ids))
            .group_by(Image.project_id)
            .subquery()
        )
        for img in (
            db.session.query(Image.id, Image.project_id, Image.name)
            .filter(Image.id.in_(db.select(first_ids)))
            .all()
        ):
            thumbs[img.project_id] = (
                f"{SERVER_URL}/{app.config['UPLOAD_FOLDER']}/project_{img.project_id}/{img.name}_{img.id}_thumbnail.jpg"
            )
        for j in IiifDownloadJob.query.filter(IiifDownloadJob.project_id.in_(ids)).all():
            iiif_jobs.setdefault(j.project_id, j)
        for j in BatchTranscribeJob.query.filter(BatchTranscribeJob.project_id.in_(ids)).all():
            tx_jobs.setdefault(j.project_id, j)
        for s in ProjectSharing.query.filter(ProjectSharing.project_id.in_(ids)).all():
            shares.setdefault(s.project_id, []).append(s.user_id)
    stats = _project_stats(ids) if with_stats else {}
    evals = _model_eval_summaries(ids)

    results = []
    for p in projects:
        iiif_job = iiif_jobs.get(p.id)
        transcribe_job = tx_jobs.get(p.id)
        result = {
            "id": p.id,
            "name": p.name,
            "type": p.type,
            "iiif_url": p.iiif_url,
            "first_thumbnail": thumbs.get(p.id),
            "owner_id": p.owner_id,
            "is_owner": p.owner_id == current_user.id,
            "red_sensitivity": p.red_sensitivity,
            "red_sensitivity_source": p.red_sensitivity_source,
            "table_structure": p.table_structure or "content",
            "page_width_mm": p.page_width_mm,
            "page_height_mm": p.page_height_mm,
            "px_per_mm": p.px_per_mm,
            "iiif_download_job": {
                "status": iiif_job.status,
                "current_page": iiif_job.current_page,
                "total_pages": iiif_job.total_pages,
                "start_page": iiif_job.start_page,
                "error_message": iiif_job.error_message,
            } if iiif_job else None,
            "batch_transcribe_job": {
                "status": transcribe_job.status,
                "current_image": transcribe_job.current_image,
                "total_images": transcribe_job.total_images,
                "model_name": transcribe_job.model_name,
                "mode": transcribe_job.mode,
                "error_message": transcribe_job.error_message,
            } if transcribe_job else None,
        }
        result.update({"model_quality": {}, "model_eval": None, "model_eval_job": None})
        result.update(evals.get(p.id, {}))
        if with_stats:
            result.update(stats[p.id])
        if p.owner_id == current_user.id:
            result["shared_users"] = shares.get(p.id, [])
        results.append(result)
    return results


def _visible_projects(current_user):
    owned = Project.query.filter_by(owner_id=current_user.id).all()
    shared_ids = [ps.project_id for ps in ProjectSharing.query.filter_by(user_id=current_user.id).all()]
    shared = Project.query.filter(Project.id.in_(shared_ids)).all() if shared_ids else []
    return owned, shared


@app.route("/api/projects", methods=["GET"])
@jwt_required()
def get_projects():
    """?stats=0 returns the list without image/row counts and models, which
    is what makes it instant; the client then fetches /api/projects/stats."""
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        with_stats = request.args.get("stats", "1") != "0"
        owned_projects, shared_projects = _visible_projects(current_user)
        owned_result = format_projects(owned_projects, current_user, with_stats)
        shared_result = format_projects(shared_projects, current_user, with_stats)

        logger.info(f"Retrieved {len(owned_projects)} owned and {len(shared_projects)} shared projects for user {current_user.username}")
        return jsonify({"owned": owned_result, "shared": shared_result})
    except Exception as e:
        logger.error(f"Error in get_projects: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500


@app.route("/api/projects/stats", methods=["GET"])
@jwt_required()
def get_projects_stats():
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401
        owned, shared = _visible_projects(current_user)
        stats = _project_stats([p.id for p in owned + shared])
        return jsonify({str(pid): v for pid, v in stats.items()})
    except Exception as e:
        logger.error(f"Error in get_projects_stats: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/red-sensitivity/calibrate", methods=["POST"])
@jwt_required()
def calibrate_project_red_sensitivity(project_id):
    """Work out the red level from sample pages now and save it on the
    project, replacing any earlier value (manual ones included - the user
    asked for it)."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    try:
        sensitivity, info = calibrate_red_sensitivity(project_id)
    except Exception as e:
        logger.exception("Red calibration failed for project %s", project_id)
        return jsonify({"error": f"Calibration failed: {e}"}), 500
    if sensitivity is None:
        return jsonify({"error": f"Could not determine the red level: {info}"}), 422
    project.red_sensitivity = sensitivity
    project.red_sensitivity_source = "auto"
    db.session.commit()
    return jsonify({
        "red_sensitivity": project.red_sensitivity,
        "red_sensitivity_source": project.red_sensitivity_source,
        "red_fraction": info["red_fraction"],
    })


@app.route("/api/projects/<int:project_id>/red-sensitivity", methods=["PUT"])
@jwt_required()
def set_project_red_sensitivity(project_id):
    """Manual override of a project's red-detection level (0-100), or
    {"sensitivity": null} to drop it so the next automatic run recalibrates."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    body = request.get_json(silent=True) or {}
    value = body.get("sensitivity")
    project = Project.query.get_or_404(project_id)
    if value is None:
        project.red_sensitivity = None
        project.red_sensitivity_source = None
    else:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return jsonify({"error": "sensitivity must be a number"}), 400
        project.red_sensitivity = max(0.0, min(100.0, value))
        project.red_sensitivity_source = "manual"
    db.session.commit()
    return jsonify({
        "red_sensitivity": project.red_sensitivity,
        "red_sensitivity_source": project.red_sensitivity_source,
    })


# Bulk AI autofix of already-transcribed text. One AI call per page (~30 s), so
# this runs as a single background thread. Progress lives in the BulkAiJob row
# (not in memory) so that a server restart can pick the job up again - see
# auto_resume_interrupted_jobs.
_bulk_ai_stop = threading.Event()
_bulk_ai_start_lock = threading.Lock()


def _bulk_ai_page_ids(project_ids):
    """Every transcribed page of the projects, in project order then page
    order - stable between runs, which is what lets `done` mean something
    after a restart."""
    page_ids = []
    for pid in project_ids:
        page_ids += [
            i for (i,) in db.session.query(Image.id)
            .filter(Image.project_id == pid,
                    Image.transcribed_text.isnot(None),
                    Image.transcribed_text != "")
            .order_by(Image.id.asc()).all()
        ]
    return page_ids


def _bulk_ai_summary(job):
    if job is None:
        return {"running": False}
    return {
        "running": job.status in ("pending", "running"),
        "status": job.status,
        "done": job.done or 0,
        "total": job.total or 0,
        "changed": job.changed or 0,
        "projects": job.projects or 0,
        "skipped": job.skipped or 0,
        "error": job.error_message,
    }


def _run_bulk_ai_autofix(job_id, flask_app):
    with flask_app.app_context():
        job = BulkAiJob.query.get(job_id)
        try:
            project_ids = json.loads(job.project_ids_json)
            page_ids = _bulk_ai_page_ids(project_ids)
            job.total = len(page_ids)
            job.status = "running"
            db.session.commit()
            for n in range(job.done or 0, len(page_ids)):
                if _bulk_ai_stop.is_set():
                    job.status = "cancelled"
                    db.session.commit()
                    return
                img = Image.query.get(page_ids[n])
                if img is not None and img.transcribed_text:
                    old = img.transcribed_text
                    # Same order as during transcription: the deterministic
                    # find/replace first, so the model only judges what is left.
                    new = ai_autofix_best_effort(apply_autofix(old))
                    if new != old:
                        # transcribed_text only: auto_transcribed_text stays the
                        # model's raw output, and human_edited is left alone.
                        img.transcribed_text = new
                        job.changed = (job.changed or 0) + 1
                # Page text and progress commit together, so `done` is exact
                # and a restart never repeats or skips a page.
                job.done = n + 1
                db.session.commit()
            job.status = "completed"
            db.session.commit()
        except Exception as e:
            logger.exception("Bulk AI autofix failed")
            db.session.rollback()
            job = BulkAiJob.query.get(job_id)
            if job is not None:
                job.status = "failed"
                job.error_message = str(e)
                db.session.commit()
        finally:
            logger.info("Bulk AI autofix job %s ended", job_id)


def _launch_bulk_ai_thread(job_id):
    _bulk_ai_stop.clear()
    Thread(target=_run_bulk_ai_autofix, args=(job_id, app), daemon=True).start()


@app.route("/api/projects/ai-autofix", methods=["POST"])
@jwt_required()
def start_bulk_ai_autofix():
    """Send the transcribed text of the given owned projects (all of them when
    no ids are given) through find/replace + AI autofix, in the background."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    body = request.get_json(silent=True) or {}
    ids = body.get("project_ids")
    owned = {p.id: p for p in Project.query.filter_by(owner_id=current_user.id).all()}
    wanted = [int(i) for i in ids] if ids else list(owned)
    busy = {
        j.project_id for j in BatchTranscribeJob.query.filter(
            BatchTranscribeJob.project_id.in_(wanted),
            BatchTranscribeJob.status.in_(("running", "pending")),
        ).all()
    }
    project_ids = [i for i in wanted if i in owned and i not in busy]
    if not project_ids:
        return jsonify({"error": "No eligible projects (transcription may be in progress)"}), 400
    with _bulk_ai_start_lock:
        if BulkAiJob.query.filter(BulkAiJob.status.in_(("pending", "running"))).first():
            return jsonify({"error": "AI autofix is already running"}), 409
        BulkAiJob.query.delete()  # only the latest run is kept
        job = BulkAiJob(
            owner_id=current_user.id, project_ids_json=json.dumps(project_ids),
            status="pending", projects=len(project_ids), skipped=len(busy),
        )
        db.session.add(job)
        db.session.commit()
        _launch_bulk_ai_thread(job.id)
    return jsonify(_bulk_ai_summary(job))


@app.route("/api/projects/ai-autofix", methods=["GET"])
@jwt_required()
def get_bulk_ai_autofix():
    return jsonify(_bulk_ai_summary(BulkAiJob.query.order_by(BulkAiJob.id.desc()).first()))


@app.route("/api/projects/ai-autofix", methods=["DELETE"])
@jwt_required()
def cancel_bulk_ai_autofix():
    _bulk_ai_stop.set()
    return jsonify({"message": "Stopping after the current page"})


PAGE_BREAK_MARK = "⏎"
_MARKUP_TAG_RE = re.compile(r"</?(?:red|func)>", re.IGNORECASE)


def _apply_text_actions(text, add_page_break, remove_page_break, strip_markup):
    """Pure text transform behind the bulk "fix old transcriptions" actions."""
    if not text:
        return text
    if strip_markup:
        had = _MARKUP_TAG_RE.search(text) is not None
        text = _MARKUP_TAG_RE.sub("", text)
        if had:
            # The tags sat between spaces, so removing them leaves doubles.
            text = re.sub(r"[ \t]{2,}", " ", text)
    if remove_page_break or add_page_break:
        text = text.rstrip()
        while text.endswith(PAGE_BREAK_MARK):
            text = text[: -len(PAGE_BREAK_MARK)].rstrip()
    if add_page_break and text:
        text += PAGE_BREAK_MARK
    return text.strip() if (strip_markup or remove_page_break or add_page_break) else text


@app.route("/api/projects/text-actions", methods=["POST"])
@jwt_required()
def bulk_text_actions():
    """Repair already-transcribed pages in the given (owned) projects:
    add/remove the prayer separator at the end of each page and/or turn
    <red>/<func> markup into plain text. Applied to both the working text and
    the model's own copy so the two stay comparable. Projects with a
    transcription running are skipped - the worker would overwrite the fix."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    body = request.get_json(silent=True) or {}
    add_pb = _as_bool(body.get("add_page_break"), False)
    remove_pb = _as_bool(body.get("remove_page_break"), False)
    strip = _as_bool(body.get("strip_markup"), False)
    if add_pb and remove_pb:
        return jsonify({"error": "Choose either adding or removing the page separator, not both"}), 400
    if not (add_pb or remove_pb or strip):
        return jsonify({"error": "No action selected"}), 400
    ids = body.get("project_ids")
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "project_ids is required"}), 400

    updated_pages = 0
    done, skipped = [], []
    for pid in ids:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            continue
        project = Project.query.get(pid)
        if project is None or project.owner_id != current_user.id:
            skipped.append({"id": pid, "reason": "not your project"})
            continue
        job = BatchTranscribeJob.query.filter_by(project_id=pid).first()
        if job and job.status in ("running", "pending"):
            skipped.append({"id": pid, "name": project.name, "reason": "transcription in progress"})
            continue
        changed = 0
        for img in Image.query.filter_by(project_id=pid).all():
            touched = False
            for field in ("transcribed_text", "auto_transcribed_text"):
                old = getattr(img, field)
                if not old:
                    continue
                new = _apply_text_actions(old, add_pb, remove_pb, strip)
                if new != old:
                    setattr(img, field, new)
                    touched = True
            changed += touched
        db.session.commit()
        updated_pages += changed
        done.append(pid)
    logger.info("Bulk text actions (add_pb=%s remove_pb=%s strip=%s) by %s: %d page(s) in %d project(s), %d skipped",
                add_pb, remove_pb, strip, current_user.username, updated_pages, len(done), len(skipped))
    return jsonify({"updated_pages": updated_pages, "projects": done, "skipped": skipped})


TABLE_STRUCTURES = ("content", "usuarium", "cantus")


@app.route("/api/projects", methods=["POST"])
@jwt_required()
def create_project():
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        data = request.json
        project = Project(
            name=data["name"],
            type=data.get("type"),
            iiif_url=data.get("iiif_url"),
            table_structure=data.get("table_structure") if data.get("table_structure") in TABLE_STRUCTURES else "content",
            owner_id=current_user.id
        )
        db.session.add(project)
        db.session.commit()
        logger.info(f"Created project with ID {project.id} for user {current_user.username}")
        return jsonify({"message": "Project created", "id": project.id})
    except Exception as e:
        logger.error(f"Error in create_project: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:id>", methods=["GET"])
@jwt_required()
def get_project(id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        project = Project.query.get_or_404(id)
        result = format_project(project, current_user)
        logger.info(f"Retrieved project with ID {id}")
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_project for ID {id}: {str(e)}")
        return jsonify({"error": f"Failed to retrieve project: {str(e)}"}), 500

@app.route("/api/projects/<int:id>", methods=["DELETE"])
@jwt_required()
def delete_project(id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        project = Project.query.get_or_404(id)
        if project.owner_id != current_user.id:
            return jsonify({"error": "Only project owner can delete"}), 403

        project_folder = os.path.join(app.config["UPLOAD_FOLDER"], f"project_{id}")
        if os.path.exists(project_folder):
            import shutil
            shutil.rmtree(project_folder)
        db.session.delete(project)
        db.session.commit()
        logger.info(f"Deleted project with ID {id} by user {current_user.username}")
        return jsonify({"message": "Project deleted"})
    except Exception as e:
        logger.error(f"Error in delete_project for ID {id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:id>", methods=["PUT"])
@jwt_required()
def update_project(id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        project = Project.query.get_or_404(id)
        if project.owner_id != current_user.id:
            return jsonify({"error": "Only project owner can update"}), 403

        data = request.json
        if "table_structure" in data and data["table_structure"] not in TABLE_STRUCTURES:
            return jsonify({"error": "Unknown table structure"}), 400
        for key, value in data.items():
            if key != 'owner_id':  # Prevent changing ownership
                setattr(project, key, value)
        db.session.commit()
        logger.info(f"Updated project with ID {id} by user {current_user.username}")
        return jsonify({"message": "Project updated"})
    except Exception as e:
        logger.error(f"Error in update_project for ID {id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

# Image Routes
@app.route("/api/projects/<int:project_id>/images", methods=["GET"])
@jwt_required()
def get_project_images(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        images = Image.query.filter_by(project_id=project_id).all()
        result = [{
            "id": img.id,
            "name": img.name,
            "original": f"{SERVER_URL}/{img.original}",
            "thumbnail": f"{SERVER_URL}/{app.config['UPLOAD_FOLDER']}/project_{project_id}/{img.name}_{img.id}_thumbnail.jpg",
            "transcribed_text": img.transcribed_text,
            "line_count": len(img.transcribed_text.split("\n")) if img.transcribed_text else 0,
            "human_edited": bool(img.human_edited),
            "auto_transcribed_text": img.auto_transcribed_text,
            "model_name": img.model_name,
            "phys_width_mm": img.phys_width_mm,
            "phys_height_mm": img.phys_height_mm,
            "px_per_mm": img.px_per_mm,
            "scale_source": img.scale_source,
            "has_layout": img.layout_analyzed_at is not None,
        } for img in images]
        logger.info(f"Retrieved {len(images)} images for project ID {project_id} by user {current_user.username}")
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_project_images for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/upload", methods=["POST"])
@jwt_required()
def upload_images(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    if "images" not in request.files:
        logger.error("No files uploaded in upload_images")
        return jsonify({"message": "No files uploaded"}), 400
    
    files = request.files.getlist("images")
    try:
        project = Project.query.get_or_404(project_id)
        uploaded_files = []
        allowed_extensions = {".jpg", ".jpeg", ".png", ".tiff", ".bmp", ".JPG", ".PNG"}
        
        project_folder = os.path.join(app.config["UPLOAD_FOLDER"], f"project_{project_id}")
        if not os.path.exists(project_folder):
            os.makedirs(project_folder)

        for file in files:
            if not file or file.filename == "":
                continue
                
            if not any(file.filename.lower().endswith(ext) for ext in allowed_extensions):
                logger.error(f"Invalid file type for {file.filename}")
                return jsonify({"message": f"Invalid file type for {file.filename}. Allowed: .jpg, .jpeg, .png, .tiff, .bmp"}), 400
                
            name_without_ext, ext = file.filename.rsplit(".", 1) if "." in file.filename else (file.filename, "")
            ext = ext.lower()

            temp_filename = f"temp_{project_id}_{file.filename}"
            temp_file_path = os.path.join(project_folder, temp_filename)
            file.save(temp_file_path)

            try:
                if not os.path.exists(temp_file_path) or os.path.getsize(temp_file_path) == 0:
                    logger.error(f"File {temp_filename} was not properly saved")
                    return jsonify({"message": f"File {temp_filename} was not properly saved"}), 500
                    
                image = Image(project_id=project_id, name=name_without_ext, original=temp_file_path)
                db.session.add(image)
                db.session.flush()
                
                final_filename = f"{name_without_ext}_{image.id}.{ext}"
                final_file_path = os.path.join(project_folder, final_filename)
                os.rename(temp_file_path, final_file_path)
                
                image.original = f"{app.config['UPLOAD_FOLDER']}/project_{project_id}/{final_filename}"

                thumbnail_filename = f"{name_without_ext}_{image.id}_thumbnail.jpg"
                thumbnail_path = os.path.join(project_folder, thumbnail_filename)
                try:
                    with PILImage.open(final_file_path) as img:
                        if img.mode not in ("RGB", "L"):
                            img = img.convert("RGB")
                        img.thumbnail((360, 240))
                        img.save(thumbnail_path, "JPEG", quality=85)
                except Exception as e:
                    os.remove(final_file_path)
                    db.session.delete(image)
                    logger.error(f"Error processing image {final_filename}: {str(e)}")
                    return jsonify({"message": f"Error processing image {final_filename}: {str(e)}"}), 500
                    
                uploaded_files.append({
                    "id": image.id,
                    "name": name_without_ext,
                    "original": f"{SERVER_URL}/{image.original}",
                    "thumbnail": f"{SERVER_URL}/{app.config['UPLOAD_FOLDER']}/project_{project_id}/{thumbnail_filename}"
                })
                
            except Exception as e:
                if os.path.exists(temp_file_path):
                    os.remove(temp_file_path)
                logger.error(f"Error uploading file {file.filename}: {str(e)}")
                return jsonify({"message": f"Error uploading file {file.filename}: {str(e)}"}), 500

        db.session.commit()
        logger.info(f"Uploaded {len(uploaded_files)} images for project ID {project_id}")
        return jsonify({"message": "Files uploaded", "files": uploaded_files})
    except Exception as e:
        logger.error(f"Error in upload_images for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/images/<int:image_id>", methods=["DELETE"])
@jwt_required()
def delete_image(image_id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        image = Image.query.get_or_404(image_id)
        if not check_project_access(image.project_id, current_user):
            return jsonify({"error": "Access denied"}), 403

        project_id = image.project_id
        name_without_ext = image.name

        original_path = image.original
        thumbnail_path = os.path.join(app.config["UPLOAD_FOLDER"], f"project_{project_id}", f"{name_without_ext}_{image_id}_thumbnail.jpg")

        if os.path.exists(original_path):
            os.remove(original_path)
        if os.path.exists(thumbnail_path):
            os.remove(thumbnail_path)

        db.session.delete(image)
        db.session.commit()
        logger.info(f"Deleted image with ID {image_id} by user {current_user.username}")
        return jsonify({"message": "Image deleted"})
    except Exception as e:
        logger.error(f"Error in delete_image for ID {image_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/images/<int:image_id>", methods=["PUT"])
@jwt_required()
def update_image(image_id):
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        image = Image.query.get_or_404(image_id)
        if not check_project_access(image.project_id, current_user):
            return jsonify({"error": "Access denied"}), 403

        data = request.json
        transcribed_text = data.get("transcribed_text", image.transcribed_text)
        image.transcribed_text = transcribed_text
        # This route is how a human edits transcribed_text (the editor's Save
        # button, and AI Auto Fix's Save). From now on automatic transcription
        # leaves this page's transcribed_text alone - see _transcribe_image_by_id.
        # Saving an empty text is a reset, not an edit worth protecting, so the
        # next automatic transcription may fill the page again.
        image.human_edited = bool(transcribed_text and transcribed_text.strip())
        db.session.commit()
        logger.info(f"Updated image with ID {image_id} by user {current_user.username}")
        return jsonify({
            "message": "Image updated",
            "image": {
                "id": image.id,
                "project_id": image.project_id,
                "name": image.name,
                "original": f"{SERVER_URL}/{image.original}",
                "transcribed_text": image.transcribed_text,
                "line_count": len(image.transcribed_text.split("\n")) if image.transcribed_text else 0,
                "human_edited": bool(image.human_edited),
                "auto_transcribed_text": image.auto_transcribed_text,
                "model_name": image.model_name,
            }
        })
    except Exception as e:
        logger.error(f"Error in update_image for ID {image_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/images/<int:image_id>/overwrite-with-auto", methods=["POST"])
@jwt_required()
def overwrite_image_with_auto(image_id):
    """Replace the human transcription with the model's own output.

    Dangerous on purpose: this is the one path that discards a human edit, so
    it is a separate, explicit action rather than something a normal OCR rerun
    does implicitly (see _transcribe_image_by_id). The client is expected to
    confirm with the user before calling this.
    """
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        image = Image.query.get_or_404(image_id)
        if not check_project_access(image.project_id, current_user):
            return jsonify({"error": "Access denied"}), 403

        if image.auto_transcribed_text is None:
            return jsonify({"error": "No automatic transcription available for this image yet"}), 400

        image.transcribed_text = image.auto_transcribed_text
        image.human_edited = False
        db.session.commit()
        logger.warning(
            "Image %s: human transcription overwritten with the automatic (%s) "
            "result by user %s", image_id, image.model_name, current_user.username,
        )
        return jsonify({
            "message": "Transcription overwritten with the automatic result",
            "image": {
                "id": image.id,
                "transcribed_text": image.transcribed_text,
                "line_count": len(image.transcribed_text.split("\n")) if image.transcribed_text else 0,
                "human_edited": bool(image.human_edited),
            }
        })
    except Exception as e:
        logger.error(f"Error in overwrite_image_with_auto for ID {image_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

# --- Layout analysis & photogrammetry --------------------------------------

def _image_scale(image):
    """(px_per_mm, source) for an image: its own calibration, else the
    manuscript's usual scale, else (None, None)."""
    if image.px_per_mm:
        return image.px_per_mm, "image"
    project = Project.query.get(image.project_id)
    if project and project.px_per_mm:
        return project.px_per_mm, "project"
    return None, None


def _layout_payload(image, layout):
    """An image's stored layout for the client. Lengths are stored in px; the
    mm block is computed here with the scale the image has *now*, so a
    photogrammetry done after the analysis needs no re-analysis."""
    import layout_analysis
    ppm, source = _image_scale(image)
    project = Project.query.get(image.project_id)
    if layout is not None:
        layout = dict(layout)
        layout.pop("mm", None)
        layout["px_per_mm"] = ppm
        mm = layout_analysis.mm_block(layout, ppm)
        if mm:
            layout["mm"] = mm
    group = None
    if project is not None:
        summary = _load_layout_summary(project)
        if summary:
            group = summary.get("assign", {}).get(str(image.id))
    return {
        "image_id": image.id,
        "image_name": image.name,
        "manuscript": project.name if project else None,
        "layout": layout,
        "schematic": layout_analysis.schematic_geometry(layout) if layout else None,
        "group": group,
        "outdated": bool(layout) and layout.get("version") != layout_analysis.ALGORITHM_VERSION,
        "analyzed_at": image.layout_analyzed_at.isoformat() if image.layout_analyzed_at else None,
        "px_per_mm": ppm,
        "scale_source": source,
        "phys_width_mm": image.phys_width_mm or (project.page_width_mm if project else None),
        "phys_height_mm": image.phys_height_mm or (project.page_height_mm if project else None),
    }


def _run_layout_analysis(image, commit=True):
    """Analyse one image and store the result on it (in px - see
    _layout_payload for mm). Returns the layout."""
    import layout_analysis
    layout = layout_analysis.analyze_layout(image.original, name=image.name)
    image.layout_json = json.dumps(layout)
    image.layout_analyzed_at = _datetime.utcnow()
    if commit:
        db.session.commit()
    return layout


def _layout_is_current(image):
    import layout_analysis
    if not image.layout_json:
        return False
    try:
        return json.loads(image.layout_json).get("version") == layout_analysis.ALGORITHM_VERSION
    except ValueError:
        return False


def _layout_after_transcription(image):
    """Every transcription also leaves the page's layout in the database (no
    AI, about a second per page). Never fails the transcription: a page the
    analysis cannot read is logged and left without a layout."""
    try:
        if not _layout_is_current(image) and os.path.exists(image.original):
            _run_layout_analysis(image)
    except Exception:
        db.session.rollback()
        logger.exception("Layout analysis after the transcription of image %s failed", image.id)


@app.route("/api/images/<int:image_id>/layout", methods=["POST"])
@jwt_required()
def analyze_image_layout(image_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    image = Image.query.get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    if not os.path.exists(image.original):
        return jsonify({"error": "Image file not found"}), 404
    try:
        layout = _run_layout_analysis(image)
    except Exception as e:
        logger.exception("Layout analysis failed for image %s", image_id)
        return jsonify({"error": f"Layout analysis failed: {e}"}), 500
    return jsonify(_layout_payload(image, layout))


@app.route("/api/images/<int:image_id>/layout", methods=["GET"])
@jwt_required()
def get_image_layout(image_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    image = Image.query.get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    layout = json.loads(image.layout_json) if image.layout_json else None
    return jsonify(_layout_payload(image, layout))


@app.route("/api/images/<int:image_id>/photogrammetry", methods=["GET"])
@jwt_required()
def get_image_photogrammetry(image_id):
    """Saved measuring segments, or segments on the automatically found leaf
    edges when the image has not been measured yet."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    image = Image.query.get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    import layout_analysis
    saved = json.loads(image.photogrammetry_json) if image.photogrammetry_json else None
    layout = json.loads(image.layout_json) if image.layout_json else None
    if layout is None:
        try:
            layout = _run_layout_analysis(image)
        except Exception:
            logger.exception("Layout analysis (for page edges) failed for image %s", image_id)
            with PILImage.open(image.original) as im:
                layout = {"empty": True, "image": {"width": im.width, "height": im.height}}
    project = Project.query.get(image.project_id)
    return jsonify({
        "image_id": image.id,
        "image_width": layout["image"]["width"],
        "image_height": layout["image"]["height"],
        "suggested": layout_analysis.page_segments(layout),
        "saved": saved,
        "phys_width_mm": image.phys_width_mm,
        "phys_height_mm": image.phys_height_mm,
        "px_per_mm": image.px_per_mm,
        "scale_source": image.scale_source,
        "project_page_width_mm": project.page_width_mm if project else None,
        "project_page_height_mm": project.page_height_mm if project else None,
        "project_px_per_mm": project.px_per_mm if project else None,
    })


def _positive_or_none(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v > 0 and math.isfinite(v) else None


@app.route("/api/images/<int:image_id>/scale", methods=["PUT"])
@jwt_required()
def set_image_scale(image_id):
    """Store an image's physical size / scale. Body:
    {phys_width_mm, phys_height_mm, px_per_mm, scale_source,
     segments (optional, photogrammetry state), apply_to_project (bool)}.
    Sending all three numbers as null clears the calibration."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    image = Image.query.get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    data = request.json or {}
    image.phys_width_mm = _positive_or_none(data.get("phys_width_mm"))
    image.phys_height_mm = _positive_or_none(data.get("phys_height_mm"))
    image.px_per_mm = _positive_or_none(data.get("px_per_mm"))
    src = data.get("scale_source")
    image.scale_source = src if src in ("page", "ruler", "manual") else None
    if "segments" in data:
        image.photogrammetry_json = json.dumps(data["segments"]) if data["segments"] else None
    project = Project.query.get(image.project_id)
    if data.get("apply_to_project") and project:
        project.page_width_mm = image.phys_width_mm
        project.page_height_mm = image.phys_height_mm
        project.px_per_mm = image.px_per_mm
    db.session.commit()
    logger.info("Scale of image %s set to %s px/mm (%s) by %s", image_id, image.px_per_mm,
                image.scale_source, current_user.username)
    return jsonify({
        "image_id": image.id,
        "phys_width_mm": image.phys_width_mm,
        "phys_height_mm": image.phys_height_mm,
        "px_per_mm": image.px_per_mm,
        "scale_source": image.scale_source,
        "project": {
            "page_width_mm": project.page_width_mm if project else None,
            "page_height_mm": project.page_height_mm if project else None,
            "px_per_mm": project.px_per_mm if project else None,
        },
    })


# --- Layout of a whole manuscript ------------------------------------------
#
# A LayoutJob analyses every page of a project (pages with a current analysis
# are skipped unless forced) and then groups the pages into layout types
# (layout_summary.group_pages). Jobs form one queue, worked through by a
# single thread in order of id; a restart puts a running job back in the
# queue. The table itself is never stored: it is computed from the pages'
# analyses with their current scales on every read.

_layout_worker_lock = threading.Lock()
_layout_worker_running = False


def _load_layout_summary(project):
    if not project.layout_summary_json:
        return None
    try:
        return json.loads(project.layout_summary_json)
    except ValueError:
        return None


def _layout_pages(project_id, with_layout=True):
    """[{"image_id", "name", "layout", "ppm", "analyzed_at"}] in page order
    (upload order = the order of the manuscript)."""
    q = Image.query.filter_by(project_id=project_id).order_by(Image.id.asc())
    if with_layout:
        q = q.options(db.undefer(Image.layout_json))
    project = Project.query.get(project_id)
    pages = []
    for img in q.all():
        layout = None
        if with_layout and img.layout_json:
            try:
                layout = json.loads(img.layout_json)
            except ValueError:
                layout = None
        pages.append({
            "image_id": img.id,
            "name": img.name,
            "layout": layout,
            "ppm": img.px_per_mm or (project.px_per_mm if project else None),
            "analyzed_at": img.layout_analyzed_at,
        })
    return pages


def _regroup_layouts(project):
    """Group the project's analysed pages into layout types and store it."""
    import layout_summary
    pages = _layout_pages(project.id)
    grouping = layout_summary.group_pages(pages)
    grouping["assign"] = {str(k): v for k, v in grouping["assign"].items()}
    grouping["created_at"] = _datetime.utcnow().isoformat()
    project.layout_summary_json = json.dumps(grouping)
    project.layout_summary_at = _datetime.utcnow()
    db.session.commit()
    return grouping


def _layout_job_dict(job):
    if job is None:
        return None
    return {
        "id": job.id,
        "project_id": job.project_id,
        "status": job.status,
        "force": bool(job.force),
        "done": job.done or 0,
        "total": job.total or 0,
        "failed_pages": job.failed_pages or 0,
        "error": job.error_message,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def _layout_summary_payload(project):
    """Everything the manuscript layout dialog shows."""
    import layout_summary
    import layout_analysis
    grouping = _load_layout_summary(project)
    pages = _layout_pages(project.id)
    by_id = {p["image_id"]: p for p in pages if p["layout"]}
    job = LayoutJob.query.filter_by(project_id=project.id).order_by(LayoutJob.id.desc()).first()
    current = sum(1 for p in pages if p["layout"] and p["layout"].get("version") == layout_analysis.ALGORITHM_VERSION)
    out = {
        "project_id": project.id,
        "manuscript": project.name,
        "pages": len(pages),
        "analyzed": sum(1 for p in pages if p["layout"]),
        "current": current,
        "job": _layout_job_dict(job),
        "summary_at": project.layout_summary_at.isoformat() if project.layout_summary_at else None,
        "rows": [],
        "groups": [],
        "stale": False,
    }
    if not grouping:
        return out
    rows, by_letter = layout_summary.summary_rows(grouping, by_id)
    out["rows"] = rows
    assign = grouping.get("assign", {})
    groups = []
    for g in grouping["groups"]:
        rep = by_id.get(g["representative"])
        groups.append({
            "letter": g["letter"],
            "image_ids": g["image_ids"],
            "pages": [by_id[i]["name"] for i in g["image_ids"] if i in by_id],
            "representative": g["representative"],
            "representative_name": rep["name"] if rep else None,
            "schematic": layout_analysis.schematic_geometry(rep["layout"]) if rep else None,
            "filename": layout_summary.schematic_filename(project.name, g["letter"]),
            "row": by_letter.get(g["letter"]),
        })
    out["groups"] = groups
    out["assign"] = assign
    out["skipped"] = [p["name"] for p in pages if p["image_id"] in set(grouping.get("skipped", []))]
    # the grouping is out of date when a page was (re)analysed after it, or
    # pages came or went
    grouped = set(int(k) for k in assign) | set(grouping.get("skipped", []))
    present = {p["image_id"] for p in pages if p["layout"]}
    newer = any(p["analyzed_at"] and project.layout_summary_at and p["analyzed_at"] > project.layout_summary_at
                for p in pages)
    out["stale"] = newer or not present <= grouped or not {int(k) for k in assign} <= present
    return out


def _run_layout_job(job_id):
    """Analyse the pages of one job's project, then group them."""
    job = LayoutJob.query.get(job_id)
    project = Project.query.get(job.project_id) if job else None
    if job is None or project is None:
        return
    job.status = "running"
    job.error_message = None
    db.session.commit()
    images = Image.query.filter_by(project_id=project.id).order_by(Image.id.asc()).all()
    job.total = len(images)
    db.session.commit()
    failed = job.failed_pages or 0
    start = job.done or 0
    for n in range(start, len(images)):
        db.session.refresh(job)
        if job.status == "cancelled":
            return
        img = images[n]
        try:
            if (job.force or not _layout_is_current(img)) and os.path.exists(img.original):
                _run_layout_analysis(img, commit=False)
        except Exception as e:
            db.session.rollback()
            failed += 1
            logger.warning("Layout analysis of image %s failed: %s", img.id, e)
        job = LayoutJob.query.get(job_id)
        job.done = n + 1
        job.failed_pages = failed
        db.session.commit()
    _regroup_layouts(project)
    job = LayoutJob.query.get(job_id)
    job.status = "completed"
    db.session.commit()


def _layout_worker():
    global _layout_worker_running
    with app.app_context():
        try:
            while True:
                job = (LayoutJob.query.filter(LayoutJob.status == "pending")
                       .order_by(LayoutJob.id.asc()).first())
                if job is None:
                    break
                try:
                    _run_layout_job(job.id)
                except Exception as e:
                    logger.exception("Layout job %s failed", job.id)
                    db.session.rollback()
                    j = LayoutJob.query.get(job.id)
                    if j is not None:
                        j.status = "failed"
                        j.error_message = str(e)
                        db.session.commit()
        finally:
            with _layout_worker_lock:
                _layout_worker_running = False
            db.session.remove()


def _start_layout_worker():
    """Start the queue's worker unless it is already running."""
    global _layout_worker_running
    with app.app_context():
        if not LayoutJob.query.filter(LayoutJob.status == "pending").first():
            return
    with _layout_worker_lock:
        if _layout_worker_running:
            return
        _layout_worker_running = True
    Thread(target=_layout_worker, daemon=True).start()


def _enqueue_layout_jobs(project_ids, owner_id, force):
    queued, already = [], []
    for pid in project_ids:
        active = LayoutJob.query.filter(LayoutJob.project_id == pid,
                                        LayoutJob.status.in_(("pending", "running"))).first()
        if active:
            already.append(pid)
            continue
        db.session.add(LayoutJob(project_id=pid, owner_id=owner_id, force=bool(force), status="pending"))
        queued.append(pid)
    db.session.commit()
    _start_layout_worker()
    return queued, already


@app.route("/api/projects/<int:project_id>/layout-analysis", methods=["POST"])
@jwt_required()
def start_project_layout_analysis(project_id):
    """Queue the layout analysis of a whole manuscript. Body: {force}
    (re-analyse pages that already have a current analysis)."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    body = request.get_json(silent=True) or {}
    _enqueue_layout_jobs([project_id], current_user.id, _as_bool(body.get("force"), False))
    return jsonify(_layout_summary_payload(Project.query.get_or_404(project_id)))


@app.route("/api/projects/<int:project_id>/layout-analysis", methods=["DELETE"])
@jwt_required()
def cancel_project_layout_analysis(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    for job in LayoutJob.query.filter(LayoutJob.project_id == project_id,
                                      LayoutJob.status.in_(("pending", "running"))).all():
        job.status = "cancelled"
    db.session.commit()
    return jsonify(_layout_summary_payload(Project.query.get_or_404(project_id)))


@app.route("/api/layout-analysis/queue", methods=["POST"])
@jwt_required()
def queue_layout_analysis():
    """Queue several manuscripts. Body: {project_ids, force}."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    body = request.get_json(silent=True) or {}
    ids = body.get("project_ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "project_ids is required"}), 400
    allowed = [int(i) for i in ids if check_project_access(int(i), current_user)]
    if not allowed:
        return jsonify({"error": "No accessible projects"}), 403
    queued, already = _enqueue_layout_jobs(allowed, current_user.id, _as_bool(body.get("force"), False))
    return jsonify({"queued": queued, "already_queued": already, "jobs": _layout_queue_list(current_user)})


def _layout_queue_list(user):
    jobs = (LayoutJob.query.filter(LayoutJob.status.in_(("pending", "running")))
            .order_by(LayoutJob.id.asc()).all())
    recent = (LayoutJob.query.filter(LayoutJob.owner_id == user.id,
                                     LayoutJob.status.in_(("completed", "failed", "cancelled")))
              .order_by(LayoutJob.id.desc()).limit(20).all())
    names = {p.id: p.name for p in Project.query.filter(
        Project.id.in_({j.project_id for j in jobs + recent})).all()} if (jobs or recent) else {}
    out = []
    for j in jobs + recent:
        if not check_project_access(j.project_id, user):
            continue
        d = _layout_job_dict(j)
        d["project_name"] = names.get(j.project_id)
        out.append(d)
    return out


@app.route("/api/layout-analysis/queue", methods=["GET"])
@jwt_required()
def get_layout_analysis_queue():
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    return jsonify({"jobs": _layout_queue_list(current_user)})


@app.route("/api/projects/<int:project_id>/layout-summary", methods=["GET"])
@jwt_required()
def get_project_layout_summary(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    return jsonify(_layout_summary_payload(Project.query.get_or_404(project_id)))


@app.route("/api/projects/<int:project_id>/layout-summary/regroup", methods=["POST"])
@jwt_required()
def regroup_project_layouts(project_id):
    """Group the pages again from the analyses already stored (no analysis)."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    _regroup_layouts(project)
    return jsonify(_layout_summary_payload(project))


def _png_response(data, filename):
    resp = make_response(data)
    resp.headers["Content-Type"] = "image/png"
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp


@app.route("/api/projects/<int:project_id>/layout-summary/schematic/<letter>.png", methods=["GET"])
@jwt_required()
def get_layout_group_schematic(project_id, letter):
    import layout_analysis
    import layout_summary
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    grouping = _load_layout_summary(project) or {}
    g = next((g for g in grouping.get("groups", []) if g["letter"] == letter), None)
    if g is None:
        return jsonify({"error": "No such layout"}), 404
    img = Image.query.options(db.undefer(Image.layout_json)).get(g["representative"])
    png = layout_analysis.render_schematic_png(json.loads(img.layout_json)) if img and img.layout_json else None
    if not png:
        return jsonify({"error": "No layout to draw"}), 404
    return _png_response(png, layout_summary.schematic_filename(project.name, letter))


@app.route("/api/images/<int:image_id>/layout/schematic.png", methods=["GET"])
@jwt_required()
def get_image_layout_schematic(image_id):
    import layout_analysis
    import layout_summary
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    image = Image.query.options(db.undefer(Image.layout_json)).get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    png = layout_analysis.render_schematic_png(json.loads(image.layout_json)) if image.layout_json else None
    if not png:
        return jsonify({"error": "No layout to draw"}), 404
    project = Project.query.get(image.project_id)
    letter = ((_load_layout_summary(project) or {}).get("assign", {}).get(str(image.id))) or "A"
    return _png_response(png, layout_summary.schematic_filename(project.name if project else "manuscript", letter))


@app.route("/api/projects/<int:project_id>/layout-summary/export.zip", methods=["GET"])
@jwt_required()
def export_project_layout_summary(project_id):
    """The summary table (CSV) and one diagram per layout type, zipped."""
    import layout_analysis
    import layout_summary
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    grouping = _load_layout_summary(project)
    if not grouping:
        return jsonify({"error": "The manuscript has not been analysed yet"}), 404
    pages = _layout_pages(project.id)
    by_id = {p["image_id"]: p for p in pages if p["layout"]}
    rows, _ = layout_summary.summary_rows(grouping, by_id)
    pngs = {}
    for g in grouping["groups"]:
        rep = by_id.get(g["representative"])
        if rep:
            pngs[g["letter"]] = layout_analysis.render_schematic_png(rep["layout"])
    data = layout_summary.build_zip(project.name, rows, pngs)
    resp = make_response(data)
    resp.headers["Content-Type"] = "application/zip"
    resp.headers["Content-Disposition"] = f'attachment; filename="Layout_{layout_summary.safe_name(project.name)}.zip"'
    return resp


# ---------------------------------------------------------------------------
# Automatic model selection (see model_evaluation.py for the method)
# ---------------------------------------------------------------------------

AUTO_MODEL = "auto"  # model_name of a "best model for each manuscript" run
EVAL_DEFAULT_REFERENCE = "claude-opus-5-5"
EVAL_ACTIVE = ("pending", "running")
# A manuscript of at most this many pages is a fragment: there are no other
# pages to transcribe with a cheaper model, so its page gets the reference
# model's own (tagged) transcription. Overridable per run (fragment_max_pages).
EVAL_FRAGMENT_MAX_PAGES = 1
_eval_worker_lock = threading.Lock()
_eval_worker_running = False


class EvalError(Exception):
    pass


def _eval_model_known(model_name):
    return (resolve_model_path(model_name) is not None and model_name != "blla.mlmodel") \
        or trocr_recognizer.is_trocr_model(model_name) \
        or claude_transcriber.is_claude_model(model_name)


def _eval_page_lines(img):
    """Amount of text on a page (lines), for choosing the sample page: from
    its layout analysis (run now if missing - no AI, ~1 s), else from an
    existing transcription."""
    try:
        if not _layout_is_current(img) and os.path.exists(img.original):
            _run_layout_analysis(img)
        if img.layout_json:
            lines = model_evaluation.lines_from_layout(json.loads(img.layout_json))
            if lines is not None:
                return lines
    except Exception:
        db.session.rollback()
        logger.warning("Layout analysis of image %s failed while choosing the sample page", img.id)
    return model_evaluation.lines_from_text(img.transcribed_text or img.auto_transcribed_text)


def _eval_sample_image(project):
    """The project's stored sample page, if it still exists."""
    if not project.model_eval_image_id:
        return None
    img = Image.query.get(project.model_eval_image_id)
    return img if img is not None and img.project_id == project.id else None


def _choose_eval_page(project, repick=False, image_id=None):
    """The sample page of *project* (chosen once and stored on the project;
    repick=True chooses again, image_id sets it by hand). Returns (image, info)."""
    if image_id:
        img = Image.query.get(int(image_id))
        if img is None or img.project_id != project.id:
            raise EvalError("The chosen page does not belong to this manuscript")
        project.model_eval_image_id = img.id
        project.model_eval_image_source = "manual"
        db.session.commit()
        return img, {"reason": "chosen by hand"}
    current = _eval_sample_image(project)
    if current is not None and not repick:
        return current, {"reason": "the manuscript's stored sample page"}
    images = Image.query.filter_by(project_id=project.id).order_by(Image.id.asc()).all()
    if not images:
        raise EvalError("The manuscript has no pages")
    n = len(images)
    measured = [(i, _eval_page_lines(images[i])) for i in model_evaluation.sample_indices(n)]
    idx, info = model_evaluation.pick_sample_page(measured, n)
    img = images[idx]
    project.model_eval_image_id = img.id
    project.model_eval_image_source = "auto"
    db.session.commit()
    info["page_number"] = idx + 1
    logger.info("Model evaluation: project %s sample page %s (%d of %d): %s",
                project.id, img.name, idx + 1, n, info)
    return img, info


def _reusable_reference(project_id, image_id, reference_model):
    """An earlier reference transcription of this page by this model."""
    if not image_id:
        return None
    return (ModelEvaluation.query
            .filter(ModelEvaluation.project_id == project_id,
                    ModelEvaluation.image_id == image_id,
                    ModelEvaluation.reference_model == reference_model,
                    ModelEvaluation.reference_text.isnot(None))
            .order_by(ModelEvaluation.id.desc()).first())


def _eval_red_threshold(project):
    if project.red_sensitivity is not None:
        return red_sensitivity_to_threshold(project.red_sensitivity)
    return red_sensitivity_to_threshold(DEFAULT_RED_SENSITIVITY)


def _eval_save_best_on_page(ev, image):
    """The sample page is already transcribed by the winning model; if the
    page has no transcription yet, keep that text instead of transcribing it
    again (for a one-page fragment that is the whole manuscript)."""
    if not ev.best_model or _page_done(image):
        return False
    best = next((r for r in ev.results if r.model_name == ev.best_model and r.text), None)
    if best is None:
        return False
    text = best.text.strip() + "⏎"
    image.auto_transcribed_text = text
    image.model_name = ev.best_model
    image.auto_transcribed_at = _datetime.utcnow()
    if not image.human_edited:
        image.transcribed_text = text
    db.session.commit()
    _layout_after_transcription(image)
    return True


def _is_fragment(project_id, max_pages):
    return Image.query.filter_by(project_id=project_id).count() <= max(0, int(max_pages or 0))


def _eval_transcribe_fragment(ev, image):
    """A fragment's page gets the reference model's normal transcription -
    the tagged prompt (rubrics, functions, ⏎), not the plain reference text -
    unless it already has a transcription."""
    if _page_done(image):
        return False
    res = transcribe_image_by_id(image.id, ev.reference_model, user_id=ev.user_id,
                                 add_page_break=True, persist=True)
    if isinstance(res, tuple):
        logger.warning("Fragment transcription of page %s with %s failed: %s",
                       image.name, ev.reference_model, res[0])
        return False
    return True


def _run_model_evaluation(eval_id, stop_event=None):
    """Run one evaluation to the end. Does not take _transcribe_lock - the
    caller holds it (queue worker, or the transcription job it is part of)."""
    ev = ModelEvaluation.query.get(eval_id)
    project = Project.query.get(ev.project_id) if ev else None
    if ev is None or project is None:
        return ev

    def cancelled():
        if stop_event is not None and stop_event.is_set():
            return True
        db.session.refresh(ev)
        return ev.status == "cancelled"

    def phase(text):
        ev.phase = text
        db.session.commit()

    opts = json.loads(ev.options_json or "{}")
    models = [m for m in json.loads(ev.models_json or "[]") if m != ev.reference_model]
    ev.status = "running"
    ev.error_message = None
    ev.done = 0
    ev.total = len(models) + 1
    ModelEvaluationResult.query.filter_by(evaluation_id=ev.id).delete()
    phase("Choosing the sample page")

    image, info = _choose_eval_page(project, repick=opts.get("repick_page", False),
                                    image_id=opts.get("image_id"))
    ev.image_id = image.id
    opts["page_info"] = info
    ev.options_json = json.dumps(opts)
    db.session.commit()
    if not os.path.exists(image.original):
        raise EvalError(f"Image file of page {image.name} is missing")

    prev = None if opts.get("fresh_reference") else _reusable_reference(project.id, image.id, ev.reference_model)
    if prev is not None and prev.id != ev.id:
        ev.reference_text = prev.reference_text
        ev.reference_reused = True
    else:
        phase(f"Reference transcription ({ev.reference_model})")
        res = transcribe_image_by_id(image.id, ev.reference_model, user_id=ev.user_id,
                                     persist=False, plain=True)
        if isinstance(res, tuple):
            raise EvalError(f"Reference transcription failed: {res[0]}")
        ev.reference_text = (res["text"] or "").strip()
        ev.reference_reused = False
    ev.done = 1
    db.session.commit()
    if not ev.reference_text:
        raise EvalError("The reference model returned no text for the sample page")

    threshold = _eval_red_threshold(project)
    for model_name in models:
        if cancelled():
            ev.status = "cancelled"
            ev.phase = None
            db.session.commit()
            return ev
        phase(f"Transcribing with {model_name}")
        t0 = time.time()
        text, error = None, None
        try:
            res = transcribe_image_by_id(
                image.id, model_name,
                ignore_edges=opts.get("ignore_edges", True), add_page_break=False, red_threshold=threshold,
                autofix_errors=opts.get("autofix", True), ai_correct=False,
                user_id=ev.user_id, persist=False,
            )
            if isinstance(res, tuple):
                if res[1] == 200:      # kraken found no lines: an empty reading
                    text = ""
                else:
                    error = str(res[0])
            else:
                text = (res["text"] or "").strip()
        except Exception as e:
            logger.exception("Model evaluation: %s on image %s failed", model_name, image.id)
            db.session.rollback()
            error = str(e)
        db.session.add(ModelEvaluationResult(
            evaluation_id=ev.id, model_name=model_name, text=text, error=error,
            seconds=round(time.time() - t0, 1),
            similarity=None if text is None else model_evaluation.similarity_percent(ev.reference_text, text),
        ))
        ev.done += 1
        db.session.commit()

    results = [{"model_name": r.model_name, "similarity": r.similarity} for r in ev.results]
    ev.best_model, ev.best_similarity = model_evaluation.best_result(results)
    ev.status = "completed"
    ev.phase = None
    ev.finished_at = _datetime.utcnow()
    db.session.commit()
    try:
        if _is_fragment(project.id, opts.get("fragment_max_pages", EVAL_FRAGMENT_MAX_PAGES)):
            phase(f"Transcribing the fragment with {ev.reference_model}")
            if _eval_transcribe_fragment(ev, image):
                opts["fragment_transcribed"] = True
                ev.options_json = json.dumps(opts)
            ev.phase = None
            db.session.commit()
        elif _eval_save_best_on_page(ev, image):
            logger.info("Model evaluation: kept %s's text as the transcription of page %s",
                        ev.best_model, image.name)
    except Exception:
        db.session.rollback()
        logger.exception("Could not store the sample page's transcription")
    logger.info("Model evaluation of project %s done: best %s (%s %%)",
                project.id, ev.best_model, ev.best_similarity)
    return ev


def _run_model_evaluation_safe(eval_id, stop_event=None):
    try:
        return _run_model_evaluation(eval_id, stop_event)
    except Exception as e:
        if not isinstance(e, EvalError):
            logger.exception("Model evaluation %s failed", eval_id)
        db.session.rollback()
        ev = ModelEvaluation.query.get(eval_id)
        if ev is not None:
            ev.status = "failed"
            ev.phase = None
            ev.error_message = str(e)
            ev.finished_at = _datetime.utcnow()
            db.session.commit()
        return ev


def _eval_worker():
    global _eval_worker_running
    with app.app_context():
        try:
            while True:
                ev = (ModelEvaluation.query
                      .filter(ModelEvaluation.status == "pending", ModelEvaluation.queued.is_(True))
                      .order_by(ModelEvaluation.id.asc()).first())
                if ev is None:
                    break
                # Same models, same GPU as the transcription jobs: one at a time.
                if not _transcribe_lock.acquire(blocking=False):
                    ev.phase = "Waiting for the running transcription to finish"
                    db.session.commit()
                    _transcribe_lock.acquire()
                try:
                    db.session.refresh(ev)
                    if ev.status == "pending":
                        _run_model_evaluation_safe(ev.id)
                finally:
                    _transcribe_lock.release()
        finally:
            with _eval_worker_lock:
                _eval_worker_running = False
            db.session.remove()


def _start_eval_worker():
    global _eval_worker_running
    with app.app_context():
        if not ModelEvaluation.query.filter(ModelEvaluation.status == "pending",
                                            ModelEvaluation.queued.is_(True)).first():
            return
    with _eval_worker_lock:
        if _eval_worker_running:
            return
        _eval_worker_running = True
    Thread(target=_eval_worker, daemon=True).start()


def _resolve_auto_model(project_id, auto, user_id, stop_event):
    """Model a "best model for each manuscript" job transcribes with: the
    best of the project's last evaluation, else the result of evaluating now
    (inline - the caller holds _transcribe_lock), else the fallback model.
    Returns (model_name, how) - how is shown in the job's message."""
    fallback = auto.get("fallback_model") or "TrOCR_Manicule_2026_Latin_Medieval"
    reference = auto.get("reference_model") or EVAL_DEFAULT_REFERENCE
    # A fragment will never be transcribed with another model, so comparing
    # is pointless: the reference model transcribes it with the tagged prompt.
    if _is_fragment(project_id, auto.get("fragment_max_pages", EVAL_FRAGMENT_MAX_PAGES)):
        if claude_transcriber.resolve_key(user_id)[0] is not None:
            return reference, "fragment - transcribed directly with the reference model"
        return fallback, "fallback model (fragment, but no Claude API key)"
    merged = _merged_quality([project_id]).get(project_id)
    if merged is not None and merged[1] and not auto.get("reevaluate"):
        return merged[1], f"best model from the last comparison ({merged[2]:.0f}%)"
    project = Project.query.get(project_id)
    sample = _eval_sample_image(project)
    reusable = _reusable_reference(project_id, sample.id, reference) if sample else None
    if reusable is None and claude_transcriber.resolve_key(user_id)[0] is None:
        return fallback, "fallback model (no Claude API key for the comparison)"
    for ev in ModelEvaluation.query.filter(ModelEvaluation.project_id == project_id,
                                           ModelEvaluation.status == "pending").all():
        ev.status = "cancelled"   # about to be done here
    ev = ModelEvaluation(
        project_id=project_id, user_id=user_id, status="pending", queued=False,
        reference_model=reference,
        models_json=json.dumps(auto.get("models") or []),
        options_json=json.dumps({"autofix": auto.get("autofix", True),
                                 "ignore_edges": auto.get("ignore_edges", True),
                                 "fragment_max_pages": auto.get("fragment_max_pages", EVAL_FRAGMENT_MAX_PAGES)}),
    )
    db.session.add(ev)
    db.session.commit()
    ev = _run_model_evaluation_safe(ev.id, stop_event)
    if ev is not None and ev.status == "completed" and ev.best_model:
        return ev.best_model, f"best model of the comparison just made ({ev.best_similarity:.0f}%)"
    why = ev.error_message if ev is not None and ev.error_message else "comparison did not finish"
    return fallback, f"fallback model ({why})"


def _last_completed_eval(project_id):
    return (ModelEvaluation.query
            .filter(ModelEvaluation.project_id == project_id, ModelEvaluation.status == "completed")
            .order_by(ModelEvaluation.id.desc()).first())


def _eval_dict(ev, with_texts=False):
    if ev is None:
        return None
    img = Image.query.get(ev.image_id) if ev.image_id else None
    opts = json.loads(ev.options_json or "{}")
    d = {
        "id": ev.id,
        "project_id": ev.project_id,
        "status": ev.status,
        "phase": ev.phase,
        "done": ev.done,
        "total": ev.total,
        "reference_model": ev.reference_model,
        "reference_reused": bool(ev.reference_reused),
        "models": json.loads(ev.models_json or "[]"),
        "best_model": ev.best_model,
        "best_similarity": ev.best_similarity,
        "error_message": ev.error_message,
        "image_id": ev.image_id,
        "image_name": img.name if img else None,
        "page_info": opts.get("page_info"),
        "created_at": ev.created_at.isoformat() + "Z" if ev.created_at else None,
        "finished_at": ev.finished_at.isoformat() + "Z" if ev.finished_at else None,
        "results": sorted(
            [{"model_name": r.model_name, "similarity": r.similarity, "seconds": r.seconds,
              "error": r.error, **({"text": r.text} if with_texts else {})}
             for r in ev.results],
            key=lambda r: -(r["similarity"] if r["similarity"] is not None else -1)),
    }
    if with_texts:
        d["reference_text"] = ev.reference_text
    return d


def _merged_quality(project_ids):
    """{project_id: (quality, best_model, best_similarity, last_eval)}.

    Quality per model merges every completed comparison made on the same
    sample page against the same reference as the latest one (the newest
    result of each model wins), so comparing a few more models later adds to
    the list instead of replacing it."""
    out = {}
    if not project_ids:
        return out
    evs = (ModelEvaluation.query
           .filter(ModelEvaluation.project_id.in_(project_ids), ModelEvaluation.status == "completed")
           .order_by(ModelEvaluation.id.desc()).all())
    latest = {}
    for e in evs:
        latest.setdefault(e.project_id, e)
    same = [e for e in evs if e.image_id == latest[e.project_id].image_id
            and e.reference_model == latest[e.project_id].reference_model]
    results = {}
    if same:
        for r in ModelEvaluationResult.query.filter(
                ModelEvaluationResult.evaluation_id.in_([e.id for e in same])).all():
            results.setdefault(r.evaluation_id, []).append(r)
    for pid, last in latest.items():
        quality = {}
        for e in same:                       # newest first
            if e.project_id != pid:
                continue
            for r in results.get(e.id, []):
                if r.model_name not in quality:
                    quality[r.model_name] = r.similarity
        quality = {m: q for m, q in quality.items() if q is not None}
        best, best_sim = model_evaluation.best_result(
            [{"model_name": m, "similarity": q} for m, q in quality.items()])
        out[pid] = (quality, best, best_sim, last)
    return out


def _model_eval_summaries(project_ids):
    """{project_id: {...}} - quality per model and the state of a comparison
    in progress, for the project list and the model dropdowns."""
    out = {}
    for pid, (quality, best, best_sim, last) in _merged_quality(project_ids).items():
        out[pid] = {
            "model_quality": quality,
            "model_eval": {
                "best_model": best,
                "best_similarity": best_sim,
                "reference_model": last.reference_model,
                "finished_at": last.finished_at.isoformat() + "Z" if last.finished_at else None,
            },
        }
    if project_ids:
        for e in ModelEvaluation.query.filter(ModelEvaluation.project_id.in_(project_ids),
                                              ModelEvaluation.status.in_(EVAL_ACTIVE)).all():
            out.setdefault(e.project_id, {})["model_eval_job"] = {
                "id": e.id, "status": e.status, "phase": e.phase, "done": e.done, "total": e.total,
            }
    return out


def _parse_eval_settings(body):
    reference = body.get("reference_model") or EVAL_DEFAULT_REFERENCE
    if not claude_transcriber.is_claude_model(reference):
        raise EvalError("The reference model must be a Claude model")
    models = body.get("models") or []
    if not isinstance(models, list) or not models:
        raise EvalError("Choose at least one model to compare")
    models = [m for m in dict.fromkeys(models) if m != reference]
    unknown = [m for m in models if not _eval_model_known(m)]
    if unknown:
        raise EvalError("Unknown or unavailable model(s): " + ", ".join(unknown))
    return reference, models


def _estimate_payload(user, project_ids, reference, models, purpose="evaluate",
                      repick=False, fresh_reference=False, reevaluate=False,
                      fragment_max_pages=EVAL_FRAGMENT_MAX_PAGES, mode="skip"):
    """What a run would cost in Claude credit. Only Claude calls cost money:
    the reference transcription (unless reused) and Claude candidates."""
    key, source = claude_transcriber.resolve_key(user.id)
    claude_models = [m for m in models if claude_transcriber.is_claude_model(m)]
    per_page = {}
    for m in dict.fromkeys([reference] + claude_models):
        usd, n = claude_transcriber.average_page_cost(
            key, m, model_evaluation.DEFAULT_PAGE_COST_USD.get(m, 0.06))
        per_page[m] = {"usd": round(usd or 0.0, 4), "basis_calls": n}
    counts = {"projects": 0, "evaluations": 0, "reference_calls": 0, "already_evaluated": 0,
              "no_pages": 0, "fragments": 0, "fragment_calls": 0}
    for pid in project_ids:
        project = Project.query.get(pid)
        if project is None:
            continue
        pages = Image.query.filter_by(project_id=pid).all()
        if not pages:
            counts["no_pages"] += 1
            continue
        counts["projects"] += 1
        fragment = len(pages) <= fragment_max_pages
        if fragment:
            counts["fragments"] += 1
            # One tagged transcription per page still to do (per page in
            # override mode of a "best model" run).
            todo = sum(1 for img in pages if (purpose == "auto_transcribe" and mode == "override")
                       or not _page_done(img))
            counts["fragment_calls"] += todo
            if purpose == "auto_transcribe":
                continue
        if purpose == "auto_transcribe" and not reevaluate:
            merged = _merged_quality([pid]).get(pid)
            if merged is not None and merged[1]:
                counts["already_evaluated"] += 1
                continue
        counts["evaluations"] += 1
        sample = None if repick else _eval_sample_image(project)
        if fresh_reference or sample is None or _reusable_reference(pid, sample.id, reference) is None:
            counts["reference_calls"] += 1
    total = (counts["reference_calls"] + counts["fragment_calls"]) * per_page[reference]["usd"] \
        + counts["evaluations"] * sum(per_page[m]["usd"] for m in claude_models)
    credit = claude_transcriber.estimated_credit(key) if key is not None else None
    remaining = credit["estimated_remaining_usd"] if credit else None
    return {
        **counts,
        "claude_calls": counts["reference_calls"] + counts["fragment_calls"]
        + counts["evaluations"] * len(claude_models),
        "local_runs": counts["evaluations"] * (len(models) - len(claude_models)),
        "per_page": per_page,
        "total_usd": round(total, 3),
        "key_available": key is not None,
        "key_source": source,
        "credit": credit,
        "sufficient": None if remaining is None else remaining >= total,
    }


def _accessible_ids(body_ids, user):
    if not isinstance(body_ids, list) or not body_ids:
        raise EvalError("project_ids is required")
    try:
        ids = [int(i) for i in body_ids]
    except (TypeError, ValueError):
        raise EvalError("project_ids must be a list of ids")
    return [i for i in dict.fromkeys(ids) if check_project_access(i, user)]


@app.route("/api/projects/<int:project_id>/model-evaluation", methods=["GET"])
@jwt_required()
def get_project_model_evaluation(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    latest = (ModelEvaluation.query.filter_by(project_id=project_id)
              .order_by(ModelEvaluation.id.desc()).first())
    last_done = _last_completed_eval(project_id)
    sample = _eval_sample_image(project)
    sample_info = None
    if sample is not None:
        ids = [i for (i,) in db.session.query(Image.id).filter_by(project_id=project_id).order_by(Image.id.asc()).all()]
        sample_info = {"image_id": sample.id, "name": sample.name,
                       "page_number": ids.index(sample.id) + 1 if sample.id in ids else None,
                       "page_count": len(ids), "source": project.model_eval_image_source,
                       "thumbnail": f"{SERVER_URL}/{app.config['UPLOAD_FOLDER']}/project_{project_id}/{sample.name}_{sample.id}_thumbnail.jpg",
                       "original": f"{SERVER_URL}/{sample.original}"}
    summary = _model_eval_summaries([project_id]).get(project_id, {})
    return jsonify({
        "sample_page": sample_info,
        "model_quality": summary.get("model_quality", {}),
        "model_eval": summary.get("model_eval"),
        "latest": _eval_dict(latest, with_texts=True),
        "last_completed": _eval_dict(last_done, with_texts=True) if last_done and (not latest or last_done.id != latest.id) else None,
    })


@app.route("/api/projects/<int:project_id>/model-evaluation/sample-page", methods=["PUT"])
@jwt_required()
def set_project_model_eval_page(project_id):
    """Set the manuscript's sample page by hand (used by the next comparison)."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    project = Project.query.get_or_404(project_id)
    if ModelEvaluation.query.filter(ModelEvaluation.project_id == project_id,
                                    ModelEvaluation.status.in_(EVAL_ACTIVE)).first():
        return jsonify({"error": "A comparison is running - stop it before changing the sample page"}), 409
    image_id = (request.get_json(silent=True) or {}).get("image_id")
    if not image_id:
        return jsonify({"error": "image_id is required"}), 400
    try:
        img, _info = _choose_eval_page(project, image_id=image_id)
    except (EvalError, ValueError, TypeError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"image_id": img.id, "name": img.name})


@app.route("/api/model-evaluation/estimate", methods=["POST"])
@jwt_required()
def estimate_model_evaluation():
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    body = request.get_json(silent=True) or {}
    try:
        ids = _accessible_ids(body.get("project_ids"), current_user)
        reference = body.get("reference_model") or EVAL_DEFAULT_REFERENCE
        models = [m for m in (body.get("models") or []) if m != reference]
    except EvalError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(_estimate_payload(
        current_user, ids, reference, models,
        purpose=body.get("purpose", "evaluate"),
        repick=_as_bool(body.get("repick_page"), False),
        fresh_reference=_as_bool(body.get("fresh_reference"), False),
        reevaluate=_as_bool(body.get("reevaluate"), False),
        fragment_max_pages=_int_or(body.get("fragment_max_pages"), EVAL_FRAGMENT_MAX_PAGES),
        mode=body.get("mode", "skip"),
    ))


@app.route("/api/model-evaluation/queue", methods=["POST"])
@jwt_required()
def queue_model_evaluation():
    """Queue the automatic model selection for one or more manuscripts.
    Body: {project_ids, reference_model, models, autofix, repick_page,
    fresh_reference, image_id (one project only)}."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    if NO_KRAKEN:
        return jsonify({"error": "Transcription service is not available (Kraken OCR is disabled)"}), 503
    body = request.get_json(silent=True) or {}
    try:
        ids = _accessible_ids(body.get("project_ids"), current_user)
        reference, models = _parse_eval_settings(body)
    except EvalError as e:
        return jsonify({"error": str(e)}), 400
    if not ids:
        return jsonify({"error": "No accessible projects"}), 403
    repick = _as_bool(body.get("repick_page"), False)
    fresh = _as_bool(body.get("fresh_reference"), False)
    image_id = body.get("image_id") if len(ids) == 1 else None
    fragment_max = _int_or(body.get("fragment_max_pages"), EVAL_FRAGMENT_MAX_PAGES)
    key = claude_transcriber.resolve_key(current_user.id)[0]
    queued, skipped = [], []
    for pid in ids:
        project = Project.query.get(pid)
        name = project.name if project else str(pid)
        if Image.query.filter_by(project_id=pid).count() == 0:
            skipped.append({"id": pid, "name": name, "reason": "no pages"})
            continue
        if ModelEvaluation.query.filter(ModelEvaluation.project_id == pid,
                                        ModelEvaluation.status.in_(EVAL_ACTIVE)).first():
            skipped.append({"id": pid, "name": name, "reason": "comparison already queued or running"})
            continue
        sample = None if (repick or image_id) else _eval_sample_image(project)
        needs_key = fresh or sample is None or _reusable_reference(pid, sample.id, reference) is None
        if needs_key and key is None:
            skipped.append({"id": pid, "name": name,
                            "reason": "no Claude API key for the reference transcription (add one in Settings)"})
            continue
        db.session.add(ModelEvaluation(
            project_id=pid, user_id=current_user.id, status="pending", queued=True,
            reference_model=reference, models_json=json.dumps(models),
            options_json=json.dumps({"autofix": _as_bool(body.get("autofix"), True),
                                     "ignore_edges": _as_bool(body.get("ignore_edges"), True),
                                     "fragment_max_pages": fragment_max,
                                     "repick_page": repick, "fresh_reference": fresh,
                                     "image_id": image_id}),
        ))
        queued.append({"id": pid, "name": name})
    db.session.commit()
    _start_eval_worker()
    return jsonify({"queued": queued, "skipped": skipped}), 202


@app.route("/api/model-evaluation/queue", methods=["DELETE"])
@jwt_required()
def cancel_model_evaluation():
    """Cancel queued/running comparisons. Body or ?project_ids=1,2 - none
    means every comparison the user can see."""
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    body = request.get_json(silent=True) or {}
    ids = body.get("project_ids")
    if ids is None and request.args.get("project_ids"):
        ids = request.args.get("project_ids").split(",")
    if ids is None:
        owned, shared = _accessible_project_ids(current_user)
        ids = owned + shared
    n = _cancel_model_evaluations([int(i) for i in ids], current_user)
    return jsonify({"cancelled": n})


def _cancel_model_evaluations(project_ids, user):
    n = 0
    for ev in ModelEvaluation.query.filter(ModelEvaluation.project_id.in_(project_ids),
                                           ModelEvaluation.queued.is_(True),
                                           ModelEvaluation.status.in_(EVAL_ACTIVE)).all():
        if check_project_access(ev.project_id, user):
            ev.status = "cancelled"
            ev.phase = None
            n += 1
    db.session.commit()
    return n


@app.route("/api/model-evaluation/queue", methods=["GET"])
@jwt_required()
def get_model_evaluation_queue():
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401
    active = (ModelEvaluation.query.filter(ModelEvaluation.status.in_(EVAL_ACTIVE))
              .order_by(ModelEvaluation.id.asc()).all())
    recent = (ModelEvaluation.query.filter(ModelEvaluation.user_id == current_user.id,
                                           ModelEvaluation.status.in_(("completed", "failed", "cancelled")))
              .order_by(ModelEvaluation.id.desc()).limit(20).all())
    names = {p.id: p.name for p in Project.query.filter(
        Project.id.in_({e.project_id for e in active + recent})).all()} if (active or recent) else {}
    jobs = []
    for e in active + recent:
        if check_project_access(e.project_id, current_user):
            d = _eval_dict(e)
            d["project_name"] = names.get(e.project_id)
            jobs.append(d)
    return jsonify({"jobs": jobs})


@app.route("/api/projects/<int:project_id>/clear-transcriptions", methods=["POST"])
@jwt_required()
def clear_project_transcriptions(project_id):
    """Blank the human (main) transcription of every image in the project.

    Only transcribed_text is cleared - auto_transcribed_text (the model's own
    output) and model_name are left alone, so nothing about what the OCR
    produced is lost; it can still be restored via overwrite-with-auto.

    Also drops this project's BatchTranscribeJob row, if any: once
    transcribed_text is blanked, a leftover "completed" record from a past
    run would otherwise make the projects list keep claiming the project is
    fully transcribed.
    """
    try:
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        if not check_project_access(project_id, current_user):
            return jsonify({"error": "Access denied"}), 403

        existing_job = BatchTranscribeJob.query.filter_by(project_id=project_id).first()
        if existing_job and existing_job.status in ACTIVE_TRANSCRIBE_STATUSES:
            return jsonify({"error": "Cancel the running transcription job before clearing"}), 409

        cleared = Image.query.filter_by(project_id=project_id).update(
            {"transcribed_text": None, "human_edited": False},
            synchronize_session=False,
        )
        if existing_job:
            db.session.delete(existing_job)
        db.session.commit()
        logger.warning(
            "Project %s: cleared the manual transcription of %d image(s) "
            "(user %s)", project_id, cleared, current_user.username,
        )
        return jsonify({"message": "Manual transcription cleared", "cleared_count": cleared})
    except Exception as e:
        logger.error(f"Error in clear_project_transcriptions for project {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

# Content Routes

@app.route("/api/projects/<int:project_id>/content", methods=["GET"])
@jwt_required()
def get_project_content(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        contents = Content.query.filter_by(project_id=project_id).all()
        result = [{
            "id": content.id,
            "project_id": content.project_id,
            "data": json.loads(content.data)
        } for content in contents]
        logger.info(f"Retrieved {len(contents)} content rows for project ID {project_id} by user {current_user.username}")
        return jsonify(result)
    except Exception as e:
        logger.error(f"Error in get_project_content for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/content/bulk", methods=["GET","POST"])
@jwt_required()
def bulk_project_content(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403
    try:
        data = request.json
        created_ids = []
        updated_ids = []
        deleted_ids = []

        # Handle create operations
        for row in data.get("create", []):
            content = Content(project_id=project_id, data=json.dumps(row))
            db.session.add(content)
            db.session.flush()  # Get the ID without committing
            created_ids.append(content.id)

        # Handle update operations
        for row in data.get("update", []):
            content = Content.query.get_or_404(row["id"])
            if content.project_id != project_id:
                return jsonify({"error": "Content does not belong to project"}), 400
            content.data = json.dumps(row)
            updated_ids.append(content.id)

        # Handle delete operations
        for content_id in data.get("delete", []):
            content = Content.query.get_or_404(content_id)
            if content.project_id != project_id:
                return jsonify({"error": "Content does not belong to project"}), 400
            db.session.delete(content)
            deleted_ids.append(content_id)

        db.session.commit()
        logger.info(f"Bulk operation for project ID {project_id}: "
                   f"Created {len(created_ids)}, Updated {len(updated_ids)}, "
                   f"Deleted {len(deleted_ids)}")

        return jsonify({
            "message": "Bulk operation completed",
            "created": created_ids,
            "updated": updated_ids,
            "deleted": deleted_ids
        })
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error in bulk_project_content for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/content", methods=["POST"])
@jwt_required()
def create_project_content(project_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        data = request.json
        content_data = data.get("data", {})
        content = Content(project_id=project_id, data=json.dumps(content_data))
        db.session.add(content)
        db.session.commit()
        logger.info(f"Created content row for project ID {project_id}")
        return jsonify({
            "message": "Content created",
            "id": content.id,
            "data": content_data
        })
    except Exception as e:
        logger.error(f"Error in create_project_content for project ID {project_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/content/<int:content_id>", methods=["PUT"])
@jwt_required()
def update_project_content(project_id, content_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        content = Content.query.get_or_404(content_id)
        if content.project_id != project_id:
            return jsonify({"error": "Content does not belong to project"}), 400
        data = request.json
        content_data = data.get("data", {})
        content.data = json.dumps(content_data)
        db.session.commit()
        logger.info(f"Updated content ID {content_id} for project ID {project_id} by user {current_user.username}")
        return jsonify({
            "message": "Content updated",
            "id": content.id,
            "data": content_data
        })
    except Exception as e:
        logger.error(f"Error in update_project_content for ID {content_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/projects/<int:project_id>/content/<int:content_id>", methods=["DELETE"])
@jwt_required()
def delete_project_content(project_id, content_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    if not check_project_access(project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    try:
        content = Content.query.get_or_404(content_id)
        if content.project_id != project_id:
            return jsonify({"error": "Content does not belong to project"}), 400
        db.session.delete(content)
        db.session.commit()
        logger.info(f"Deleted content ID {content_id} for project ID {project_id} by user {current_user.username}")
        return jsonify({"message": "Content deleted"})
    except Exception as e:
        logger.error(f"Error in delete_project_content for ID {content_id}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500


# Transcription Routes
if not NO_KRAKEN:
    @app.route("/api/transcribe/", methods=["POST"])
    @jwt_required()
    def transcribe():
        current_user = get_current_user()
        if not current_user:
            return jsonify({"error": "Authentication required"}), 401

        if "croppedImage" not in request.files:
            logger.error("No image uploaded in transcribe")
            return jsonify({"status": "error", "text": "No image uploaded"}), 400

        image_file = request.files["croppedImage"]
        temp_path = os.path.join(app.config["UPLOAD_FOLDER"], "uploaded.png")
        image_file.save(temp_path)

        model_name = request.form.get("modelName", "Tridis_Medieval_EarlyModern.mlmodel")
        # Checkbox often sends "true" string or nothing
        ignore_edges_str = request.form.get("ignoreEdges", "false")
        ignore_edges = (ignore_edges_str.lower() == 'true')
        enhanced_multi_column_str = request.form.get("enhancedMultiColumn", "false")
        enhanced_multi_column = (enhanced_multi_column_str.lower() == 'true')
        try:
            column_gap_ratio = float(request.form.get("columnGapRatio", 0.045))
        except (TypeError, ValueError):
            return jsonify({"status": "error", "text": "columnGapRatio must be a number"}), 400
        column_gap_ratio = max(0.015, min(0.165, column_gap_ratio))

        try:
            with _page_admission.page("uploaded crop"):
                try:
                    transcribed_results = transcribe_image(temp_path, model_name, ignore_edges=ignore_edges, enhanced_multi_column=enhanced_multi_column, column_gap_ratio=column_gap_ratio)
                finally:
                    _page_admission.release_page_memory()
            if isinstance(transcribed_results, tuple):
                logger.error(f"Error in transcribe: {transcribed_results[0]}")
                return jsonify({"status": "error", "text": transcribed_results[0]}), transcribed_results[1]
            logger.info("Transcription successful")
            return jsonify({"status": "success", "text": transcribed_results["text"], "lines": transcribed_results["lines"]})
        except Exception as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            logger.error(f"Error in transcribe: {str(e)}")
            return jsonify({"status": "error", "text": str(e)}), 500

# Transcribe by image ID route (always available, even without kraken)
@app.route("/api/transcribe/<int:image_id>", methods=["POST"])
@jwt_required()
def transcribe_by_id(image_id):
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    image = Image.query.get_or_404(image_id)
    if not check_project_access(image.project_id, current_user):
        return jsonify({"error": "Access denied"}), 403

    if NO_KRAKEN:
        return jsonify({"status": "error", "message": "Transcription service is not available (Kraken OCR is disabled)"}), 503

    model_name = request.form.get("modelName", "Tridis_Medieval_EarlyModern.mlmodel")
    ignore_edges_str = request.form.get("ignoreEdges", "false")
    ignore_edges = (ignore_edges_str.lower() == 'true')
    add_page_break_str = request.form.get("addPageBreak", "false")
    add_page_break = (add_page_break_str.lower() == 'true')
    enhanced_multi_column_str = request.form.get("enhancedMultiColumn", "false")
    enhanced_multi_column = (enhanced_multi_column_str.lower() == 'true')
    try:
        red_threshold = float(request.form.get("redThreshold", 5.0))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "redThreshold must be a number", "line_count": 0}), 400
    red_threshold = max(0.0, min(1_000_000.0, red_threshold))
    try:
        column_gap_ratio = float(request.form.get("columnGapRatio", 0.045))
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": "columnGapRatio must be a number", "line_count": 0}), 400
    column_gap_ratio = max(0.015, min(0.165, column_gap_ratio))
    autofix_errors_str = request.form.get("autofixErrors", "true")
    autofix_errors = (autofix_errors_str.lower() == 'true')
    ai_correct_str = request.form.get("aiCorrect", "false")
    ai_correct = (ai_correct_str.lower() == 'true')

    try:
        result = transcribe_image_by_id(
            image_id,
            model_name,
            ignore_edges=ignore_edges,
            add_page_break=add_page_break,
            red_threshold=red_threshold,
            enhanced_multi_column=enhanced_multi_column,
            column_gap_ratio=column_gap_ratio,
            autofix_errors=autofix_errors,
            ai_correct=ai_correct,
            user_id=current_user.id,
        )
        if isinstance(result, tuple):
            logger.error(f"Error in transcribe_by_id for ID {image_id}: {result[0]}")
            return jsonify({"status": "error", "message": result[0], "line_count": 0}), result[1]
        logger.info(f"Transcribed image with ID {image_id} by user {current_user.username}")
        return jsonify({
            "status": "success",
            "message": "Image transcribed and text saved",
            "line_count": len(result["lines"]),
            "device": selected_device,
        })
    except Exception as e:
        logger.error(f"Error in transcribe_by_id for ID {image_id}: {str(e)}")
        return jsonify({"status": "error", "message": str(e), "line_count": 0}), 500

@app.route("/api/transcribe/device-status", methods=["GET"])
@jwt_required()
def transcribe_device_status():
    """What device transcription actually runs on, for the GUI's status line.

    selected_device is decided once at process startup (torch.cuda.is_available()),
    so this is a fixed fact about this server process, not a per-request check.
    """
    current_user = get_current_user()
    if not current_user:
        return jsonify({"error": "Authentication required"}), 401

    is_gpu = selected_device != "cpu"
    gpu_name = None
    if is_gpu:
        try:
            gpu_name = torch.cuda.get_device_name(0)
        except Exception as e:
            logger.warning("Could not read GPU device name: %s", e)

    return jsonify({
        "device": selected_device,
        "is_gpu": is_gpu,
        "gpu_name": gpu_name,
    })

@app.route("/api/models", methods=["GET"])
@jwt_required()
def list_models():
    """Models found on this server beyond the client's built-in list: the
    custom ones in models/custom/ (rescanned on every call)."""
    custom = refresh_custom_models()
    return jsonify({
        "custom": [{"id": m, "label": model_registry.custom_model_label(m)} for m in custom],
    })


# --------------------------------------------------------------------------- #
# Claude API key, sharing and usage (per-user settings)
# --------------------------------------------------------------------------- #

def _claude_settings_payload(user):
    own = ClaudeKey.query.filter_by(owner_id=user.id).first()
    key, source = claude_transcriber.resolve_key(user.id)

    payload = {
        "models": [
            {"id": mid, "label": label, "input_usd_per_mtok": inp, "output_usd_per_mtok": out}
            for mid, (label, inp, out) in claude_transcriber.CLAUDE_MODELS.items()
        ],
        "own_key": None,
        "active": None,
        "users": [{"id": u.id, "username": u.username} for u in User.query.order_by(User.username).all() if u.id != user.id],
    }

    if own:
        shared_ids = [sh.user_id for sh in ClaudeKeyShare.query.filter_by(key_id=own.id).all()]
        payload["own_key"] = {
            "hint": own.key_hint,
            "share_with_all": bool(own.share_with_all),
            "shared_with": shared_ids,
        }

    if key is not None:
        # The key's owner sees who spent what; people using a shared key see
        # the key's totals but not each other's activity.
        usage = claude_transcriber.usage_summary(key, hours=24)
        owner = User.query.get(key.owner_id)
        labels = {mid: label for mid, (label, _i, _o) in claude_transcriber.CLAUDE_MODELS.items()}
        names = {u.id: u.username for u in User.query.all()} if source == "own" else {}

        def period(b):
            out = {
                **b["total"],
                "by_model": [
                    {"model": m, "label": labels.get(m, m), **s}
                    for m, s in sorted(b["by_model"].items(), key=lambda kv: -kv[1]["cost_usd"])
                ],
            }
            if source == "own":
                out["by_user"] = [
                    {"user_id": uid, "username": names.get(uid, str(uid)), **s}
                    for uid, s in sorted(b["by_user"].items(), key=lambda kv: -kv[1]["cost_usd"])
                ]
            return out

        active = {
            "source": source,
            "owner": owner.username if owner else None,
            "usage_24h": period(usage["recent"]),
            "usage_total": period(usage["all_time"]),
            "usage_since": usage["first_at"],
            "credit": claude_transcriber.estimated_credit(key),
        }
        payload["active"] = active
    return payload


@app.route("/api/claude/settings", methods=["GET"])
@jwt_required()
def claude_settings():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    return jsonify(_claude_settings_payload(user))


@app.route("/api/claude/key", methods=["PUT"])
@jwt_required()
def claude_set_key():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    api_key = ((request.get_json(silent=True) or {}).get("api_key") or "").strip()
    if not api_key.startswith("sk-ant-") or len(api_key) < 20:
        return jsonify({"error": "That does not look like an Anthropic API key (it starts with sk-ant-)"}), 400
    try:
        claude_transcriber.validate_key(api_key)
        encrypted = claude_transcriber.encrypt_key(api_key)
    except claude_transcriber.ClaudeError as e:
        return jsonify({"error": str(e)}), e.status if e.status in (400, 401, 403) else 502

    key = ClaudeKey.query.filter_by(owner_id=user.id).first()
    if key is None:
        key = ClaudeKey(owner_id=user.id, encrypted_key=encrypted, key_hint=claude_transcriber.key_hint(api_key))
        db.session.add(key)
    else:
        key.encrypted_key = encrypted
        key.key_hint = claude_transcriber.key_hint(api_key)
    db.session.commit()
    logger.info("User %s stored a Claude API key", user.username)
    return jsonify(_claude_settings_payload(user))


@app.route("/api/claude/key", methods=["DELETE"])
@jwt_required()
def claude_delete_key():
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    key = ClaudeKey.query.filter_by(owner_id=user.id).first()
    if key:
        ClaudeUsage.query.filter_by(key_id=key.id).delete()
        ClaudeKeyShare.query.filter_by(key_id=key.id).delete()
        db.session.delete(key)
        db.session.commit()
        logger.info("User %s removed their Claude API key", user.username)
    return jsonify(_claude_settings_payload(user))


@app.route("/api/claude/usage", methods=["DELETE"])
@jwt_required()
def claude_reset_usage():
    """Clear the usage log of the caller's own key (the credit estimate is kept)."""
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    key = ClaudeKey.query.filter_by(owner_id=user.id).first()
    if key is None:
        return jsonify({"error": "Add your own API key first"}), 400
    claude_transcriber.reset_usage(key)
    logger.info("User %s reset the usage log of their Claude API key", user.username)
    return jsonify(_claude_settings_payload(user))


@app.route("/api/claude/sharing", methods=["PUT"])
@jwt_required()
def claude_set_sharing():
    """Body: {share_with_all: bool, user_ids: [int]} - who may transcribe with the caller's key."""
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    key = ClaudeKey.query.filter_by(owner_id=user.id).first()
    if key is None:
        return jsonify({"error": "Add your own API key first"}), 400
    body = request.get_json(silent=True) or {}
    try:
        user_ids = {int(i) for i in body.get("user_ids", [])}
    except (TypeError, ValueError):
        return jsonify({"error": "user_ids must be a list of integers"}), 400
    valid = {u.id for u in User.query.filter(User.id.in_(user_ids)).all()} - {user.id} if user_ids else set()

    key.share_with_all = _as_bool(body.get("share_with_all"), False)
    ClaudeKeyShare.query.filter_by(key_id=key.id).delete()
    for uid in valid:
        db.session.add(ClaudeKeyShare(key_id=key.id, user_id=uid))
    db.session.commit()
    return jsonify(_claude_settings_payload(user))


@app.route("/api/claude/credit", methods=["PUT"])
@jwt_required()
def claude_set_credit():
    """Body: {balance_usd: number|null} - the balance the Console shows right now."""
    user = get_current_user()
    if not user:
        return jsonify({"error": "Authentication required"}), 401
    key = ClaudeKey.query.filter_by(owner_id=user.id).first()
    if key is None:
        return jsonify({"error": "Add your own API key first"}), 400
    value = (request.get_json(silent=True) or {}).get("balance_usd")
    if value in (None, ""):
        key.credit_balance_usd = None
        key.credit_balance_set_at = None
    else:
        try:
            balance = float(value)
        except (TypeError, ValueError):
            return jsonify({"error": "balance_usd must be a number"}), 400
        if balance < 0:
            return jsonify({"error": "balance_usd cannot be negative"}), 400
        key.credit_balance_usd = balance
        key.credit_balance_set_at = _datetime.utcnow()
    db.session.commit()
    return jsonify(_claude_settings_payload(user))


# Static File Serving
@app.route("/project/<path:path>")
@app.route("/new-project")
@app.route("/users")
@app.route("/login")
@app.route("/")
def serve_react_app(path=""):
    try:
        return send_from_directory(app.static_folder, "index.html")
    except Exception as e:
        logger.error(f"Error in serve_react_app: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/<path:path>")
def serve_react(path):
    try:
        if os.path.exists(os.path.join(app.static_folder, path)):
            return send_from_directory(app.static_folder, path)
        return send_from_directory(app.static_folder, "index.html")
    except Exception as e:
        logger.error(f"Error in serving path {path}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/uploads/<path:filename>")
def serve_files(filename):
    try:
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)
    except Exception as e:
        logger.error(f"Error serving file {filename}: {str(e)}")
        return jsonify({"error": "Internal server error"}), 500

@app.route("/api/ai-autofix", methods=["POST"])
def autofix():
    logger.info(f"POST /api/ai-autofix registered")
    try:
        data = request.get_json()
        if not data or 'question' not in data:
            return jsonify({"error": "Missing question in request"}), 400
        
        # Same two layers as the transcription-time autofix: mechanical
        # find/replace first, then the AI over its result. The find/replace is
        # idempotent, so it is harmless on text that already went through it
        # at transcription time, and it still applies for text that did not
        # (checkbox off, hand-typed, or imported).
        question = apply_autofix(data['question'])
        response = gpt_autofix(question, user_api_key, cache)

        if response['error']:
            return jsonify({"error": response['error']}), 500
        
        return jsonify({"text": response['text']}), 200

        #faster frontend debugging:
        #return jsonify({"text": "In libris Corberensig Momis Scicemoniamma sanctae <red>Memoriae</red> quibeatum gentianum martyrem tuum, nobis a tua bonitate concessum, benigne adiuva. Ut sicut hodierna die te auctore venerabile eius meritus sumus suscipere corpus, ita ad tuae misericordiae impetrandam interventionem ipsum mereamur habere. Per eumdem Dominum nostrum Iesum Christum Filium tuum, qui tecum vivit et regnat.\n\n<func>Oratio</func> In laude diei, in qua beati Gentiani martyris tui, cuius venerabilem corpori suscipimus oblationem hostiarum; oblationes offerrimus, precantes ut eius fiant oratione acceptae, per quem dilectionis ardore martyrio flagravit. Per Dominum.\n\n<func>Prefatio</func> Patris omnipotentis, te laudare, benedicere et glorificare, maxime in beati Gentiani martyris tui triumpho. Qui est palma martyrii glorificamus maiestatem."}),200
    
    except Exception as e:
        logger.error(f"Error in autofix: {str(e)}")
        return jsonify({"error": f"Server error: {str(e)}"}), 500


# --------------------------------------------------------------------------- #
# eCatalogus dictionaries - admin refresh
# --------------------------------------------------------------------------- #
#
# Refreshing pulls the controlled vocabularies from the canonical eCatalogus
# instance, rewrites the local cache and the browser lookups, and carries any
# genuinely new terms into ritus's own dictionaries so they appear in the table
# editor's dropdowns.
#
# It is a deliberate admin action, never wired to the upload dialog: an upload
# resolves against whatever cache is on disk, so a refresh must not be able to
# start mid-upload.

DICT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "scripts", "ecatalogus_dicts.py")
DICT_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "data", "ecatalogus")

# One refresh at a time. Two concurrent pulls would race on the same files.
_dict_refresh_lock = threading.Lock()


def _dict_status():
    """Read the sidecars the pull script leaves beside each cached vocabulary."""
    dictionaries = []
    total = 0
    newest = None
    if os.path.isdir(DICT_CACHE):
        for name in sorted(os.listdir(DICT_CACHE)):
            if not name.endswith(".meta.json"):
                continue
            try:
                with open(os.path.join(DICT_CACHE, name), encoding="utf-8") as handle:
                    meta = json.load(handle)
            except (ValueError, OSError):
                continue
            dictionaries.append({
                "slug": meta.get("slug"),
                "rows": meta.get("row_count", 0),
                "fetched_at": meta.get("fetched_at"),
            })
            total += meta.get("row_count", 0) or 0
            if meta.get("fetched_at") and (newest is None or meta["fetched_at"] > newest):
                newest = meta["fetched_at"]
    return {
        "dictionaries": dictionaries,
        "count": len(dictionaries),
        "total_rows": total,
        "last_refreshed": newest,
        "source": "https://ecatalogus.ispan.pl",
        "refreshing": _dict_refresh_lock.locked(),
    }


@app.route("/api/admin/dictionaries", methods=["GET"])
@jwt_required()
def dictionaries_status():
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403
    return jsonify(_dict_status())


@app.route("/api/admin/dictionaries/refresh", methods=["POST"])
@jwt_required()
def dictionaries_refresh():
    current_user = get_current_user()
    if not current_user or not current_user.is_admin:
        return jsonify({"error": "Admin access required"}), 403

    if not _dict_refresh_lock.acquire(blocking=False):
        return jsonify({"error": "A refresh is already running."}), 409

    try:
        payload = request.get_json(silent=True) or {}
        source = payload.get("source") or "https://ecatalogus.ispan.pl"
        dry_run = bool(payload.get("dry_run"))

        before = {d["slug"]: d["rows"] for d in _dict_status()["dictionaries"]}

        steps = []
        for name, argv in (
            ("pull", ["pull", "--source", source] + (["--dry-run"] if dry_run else [])),
            ("sync", ["sync"] + (["--dry-run"] if dry_run else [])),
        ):
            result = subprocess.run(
                [sys.executable, DICT_SCRIPT] + argv,
                capture_output=True, text=True, timeout=900,
            )
            steps.append({
                "step": name,
                "ok": result.returncode == 0,
                "output": (result.stdout or "") + (result.stderr or ""),
            })
            if result.returncode != 0:
                # pull writes nothing until every download has succeeded, so a
                # failure here leaves the previous cache intact.
                logger.error("Dictionary %s failed: %s", name, result.stderr)
                return jsonify({
                    "error": "The %s step failed; the previous dictionaries are unchanged."
                             % name,
                    "steps": steps,
                }), 500

        status = _dict_status()
        changes = []
        for entry in status["dictionaries"]:
            was = before.get(entry["slug"])
            if was is not None and was != entry["rows"]:
                changes.append({"slug": entry["slug"], "before": was, "after": entry["rows"]})

        logger.info("Dictionaries refreshed by %s from %s", current_user.username, source)
        return jsonify({
            "ok": True,
            "dry_run": dry_run,
            "status": status,
            "changes": changes,
            "steps": steps,
        })
    except subprocess.TimeoutExpired:
        return jsonify({"error": "The refresh timed out; the previous dictionaries "
                                 "are unchanged."}), 504
    except Exception as error:
        logger.error("Dictionary refresh failed: %s", error)
        return jsonify({"error": "Refresh failed: %s" % error}), 500
    finally:
        _dict_refresh_lock.release()


# ---------------------------------------------------------------------------
# Automatic resume of jobs a restart interrupted
# ---------------------------------------------------------------------------
#
# reconcile_stale_jobs() (near the top of this file) marks every job whose
# thread died with the previous process as "interrupted". That made the UI
# honest, but it still left a long manuscript sitting there until somebody
# noticed and pressed Resume - and a deploy in the middle of the night means
# every project is waiting in the morning. The jobs below pick that work up on
# their own, with the same effect as pressing Resume on each project.
#
# This runs at the very bottom of the module on purpose: it starts worker
# threads, and those threads call transcribe_image_by_id and _page_admission,
# which are defined further up but only exist once the whole file has been
# imported. Resuming from reconcile_stale_jobs' position would race the import.


def _transcribe_opts_for_resume(job):
    """Rebuild the settings an interrupted transcription was started with.

    An automatic resume has nobody to ask, so the stored options matter: quietly
    finishing a manuscript with default settings, when the user chose a
    different model or turned AI correction on, would be worse than not
    resuming at all. Rows written before options were stored fall back to the
    model and mode the row does carry.
    """
    body = {}
    if job.options_json:
        try:
            body = json.loads(job.options_json)
        except (TypeError, ValueError):
            logger.warning(
                "Project %s: stored transcription options are not readable, "
                "falling back to the model and mode on the job row",
                job.project_id,
            )
            body = {}
    body.setdefault("model_name", job.model_name or "Tridis_Medieval_EarlyModern.mlmodel")
    body.setdefault("mode", job.mode or "skip")
    # A "range" row from before options were stored has no range left to resume
    # into. "skip" finishes the pages that have no text, which is the closest
    # honest answer - guessing at a range the user picked is not.
    if body.get("mode") == "range" and (body.get("range_from") is None
                                        or body.get("range_to") is None):
        logger.warning(
            "Project %s: interrupted range job has no stored range, resuming "
            "in skip mode instead", job.project_id,
        )
        body["mode"] = "skip"

    # A "best model" run that already compared models must not pay for the
    # comparison again after every restart - the stored result is used.
    if isinstance(body.get("auto_eval"), dict):
        body["auto_eval"] = dict(body["auto_eval"], reevaluate=False)

    opts, error = _parse_transcribe_options(body)
    if error:
        model = body["model_name"]
        if model == AUTO_MODEL:
            model = (job.model_name if job.model_name and job.model_name != AUTO_MODEL
                     else "TrOCR_Manicule_2026_Latin_Medieval")
        logger.warning(
            "Project %s: stored transcription options were rejected, resuming "
            "in skip mode with model %s", job.project_id, model,
        )
        opts, _ = _parse_transcribe_options({"model_name": model, "mode": "skip"})
    return opts


def _claim_auto_resume(job, progress):
    """Decide whether to pick *job* up again, and count the attempt.

    auto_resume_mark is the progress value the run that died started from, so
    anything above it means the last automatic resume got real work done and
    the crash-loop counter can be forgiven. A job that comes back to exactly
    where it started, MAX_AUTO_RESUMES times over, is taking the server down
    with it and is left for a human.
    """
    count = job.auto_resume_count or 0
    if progress > (job.auto_resume_mark or 0):
        count = 0
    if count >= MAX_AUTO_RESUMES:
        return False
    job.auto_resume_count = count + 1
    return True


def _give_up_message(what):
    return (
        "Automatic resume gave up after %d restarts that made no progress - "
        "the server keeps stopping during this %s. Press Resume to try again."
        % (MAX_AUTO_RESUMES, what)
    )


def auto_resume_interrupted_jobs():
    """Restart every job a server restart interrupted.

    Set "auto_resume_interrupted_jobs": false in domain_config.json to turn
    this off - worth knowing about when a deployment is stuck in a crash loop
    and you want the server up without it immediately loading a model again.
    """
    if not _load_domain_config().get("auto_resume_interrupted_jobs", True):
        logger.info("Automatic resume is disabled in domain_config.json")
        return

    with app.app_context():
        resumed, retired = [], []

        for job in BatchTranscribeJob.query.filter_by(status=STATUS_INTERRUPTED).all():
            project_id = job.project_id
            if NO_KRAKEN:
                logger.info(
                    "Project %s has an interrupted transcription but Kraken is "
                    "disabled (--no-kraken); leaving it for later", project_id,
                )
                continue
            if _transcribe_job_is_live(project_id):
                continue  # something already started it in this process
            if Image.query.filter_by(project_id=project_id).count() == 0:
                logger.info(
                    "Project %s has an interrupted transcription but no images; "
                    "nothing to resume", project_id,
                )
                continue

            progress = job.current_image or 0
            if not _claim_auto_resume(job, progress):
                job.error_message = _give_up_message("transcription")
                retired.append(project_id)
                continue

            opts = _transcribe_opts_for_resume(job)
            db.session.commit()  # keep the attempt count even if the start fails
            try:
                _launch_transcribe_job(project_id, opts, resume_offset=progress,
                                       auto_resumed=True)
                resumed.append(project_id)
            except Exception:
                logger.exception("Failed to auto-resume transcription for project %s",
                                 project_id)

        if retired:
            db.session.commit()

        logger.info(
            "Automatic resume: restarted %d transcription job(s) %s; left %d "
            "for manual Resume %s",
            len(resumed), resumed, len(retired), retired,
        )

        resumed_dl, retired_dl, queued_dl = [], [], []

        for job in IiifDownloadJob.query.filter_by(status=STATUS_INTERRUPTED).all():
            project_id = job.project_id
            project = Project.query.get(project_id)
            if not project or not project.iiif_url:
                continue
            if _iiif_job_is_live(project_id):
                continue

            progress = job.current_page or 0
            if not _claim_auto_resume(job, progress):
                job.error_message = _give_up_message("download")
                retired_dl.append(project_id)
                continue

            # Same arithmetic as pressing Resume: pages already on disk are not
            # fetched again.
            start_page = progress + 1
            job.start_page = start_page
            job.auto_resume_mark = progress
            job.error_message = None

            domain = _iiif_domain(project.iiif_url)
            if domain in _iiif_running_by_domain:
                # One download per domain; this one waits its turn and is
                # promoted when the running one finishes.
                job.status = "waiting"
                db.session.commit()
                queued_dl.append(project_id)
                continue

            job.status = "pending"
            db.session.commit()
            try:
                _launch_iiif_thread(project_id, job.id, project.iiif_url,
                                    app.config["UPLOAD_FOLDER"], start_page)
                resumed_dl.append(project_id)
            except Exception:
                logger.exception("Failed to auto-resume download for project %s",
                                 project_id)

        if retired_dl:
            db.session.commit()

        # Process Table analyses: no partial state worth keeping (the table is
        # replaced in one transaction at the very end), so the run starts over.
        # A run that dies the same way MAX_AUTO_RESUMES times is left alone.
        for bp in BatchProcessing.query.filter_by(status=STATUS_INTERRUPTED).all():
            if (bp.auto_resume_count or 0) >= MAX_AUTO_RESUMES:
                bp.error_message = _give_up_message("analysis")
                db.session.commit()
                continue
            bp.auto_resume_count = (bp.auto_resume_count or 0) + 1
            bp.status = "running"
            bp.progress = 0.0
            bp.processed_rows = 0
            bp.error_message = None
            db.session.commit()
            try:
                _launch_batch_process(bp.id, bp.project_id, bp.similarity_threshold,
                                      bp.method or batch_analysis.DEFAULT_METHOD)
                logger.info("Automatic resume: restarted table analysis for project %s", bp.project_id)
            except Exception:
                logger.exception("Failed to auto-resume table analysis for project %s", bp.project_id)

        for aj in BulkAiJob.query.filter_by(status=STATUS_INTERRUPTED).all():
            if not _claim_auto_resume(aj, aj.done or 0):
                aj.error_message = _give_up_message("AI autofix")
                db.session.commit()
                continue
            aj.auto_resume_mark = aj.done or 0
            aj.status = "pending"
            aj.error_message = None
            db.session.commit()
            _launch_bulk_ai_thread(aj.id)
            logger.info("Automatic resume: restarted AI autofix at page %s", (aj.done or 0) + 1)
            break  # one at a time

        logger.info(
            "Automatic resume: restarted %d download(s) %s, queued %d behind a "
            "busy domain %s; left %d for manual Resume %s",
            len(resumed_dl), resumed_dl, len(queued_dl), queued_dl,
            len(retired_dl), retired_dl,
        )


auto_resume_interrupted_jobs()
_start_layout_worker()
_start_eval_worker()


def open_browser():
    if not os.environ.get("WERKZEUG_RUN_MAIN"):
        webbrowser.open_new("http://127.0.0.1:5000")

if __name__ == "__main__":
    open_browser()
    app.run(host="127.0.0.1", port=5000, debug=True)
