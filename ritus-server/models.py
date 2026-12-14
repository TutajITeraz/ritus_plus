from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime

# Initialize SQLAlchemy (will be bound to app in krakenServer.py)
db = SQLAlchemy()

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(128), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    owned_projects = db.relationship('Project', backref='owner', cascade='all, delete-orphan', lazy=True)
    shared_projects = db.relationship('Project', secondary='project_sharing', backref='shared_users', lazy=True, cascade='all, delete')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(50))
    iiif_url = db.Column(db.String(200))
    owner_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    # Red-ink detection sensitivity (UI percent, 0-100) for this manuscript,
    # because ink colour differs between manuscripts. NULL = not determined
    # yet. red_sensitivity_source says who set it: 'auto' (calibrated from
    # sample pages) or 'manual' (the user's override, never recalibrated).
    red_sensitivity = db.Column(db.Float)
    red_sensitivity_source = db.Column(db.String(10))
    # Which table structure the project's rows are stored in: 'content'
    # (eCatalogus), 'usuarium' or 'cantus' (Cantus Index). Rows carry no marker
    # of their own, so the editor and the bulk converter read it from here.
    table_structure = db.Column(db.String(20), nullable=False, default='content', server_default='content')
    # Physical size of the manuscript's leaves (mm) and the usual image scale
    # (px per mm), set from the photogrammetry dialog or typed in. Images
    # without their own calibration fall back to px_per_mm from here.
    page_width_mm = db.Column(db.Float)
    page_height_mm = db.Column(db.Float)
    px_per_mm = db.Column(db.Float)
    # Layout of the whole manuscript (layout_summary.group_pages, JSON): which
    # page belongs to which layout type (A, B, ...). Only ids - the table is
    # computed from the pages' own analyses on every read, with their current
    # scales, so a later photogrammetry shows up without re-analysing.
    layout_summary_json = db.deferred(db.Column(db.Text))
    layout_summary_at = db.Column(db.DateTime)
    # The page the automatic model selection compares models on (see
    # model_evaluation.py), kept so later runs reuse it - and its reference
    # transcription. source: 'auto' (picked by line counts) or 'manual'.
    model_eval_image_id = db.Column(db.Integer)
    model_eval_image_source = db.Column(db.String(10))
    contents = db.relationship('Content', backref='project', cascade='all, delete-orphan')
    batch_processes = db.relationship('BatchProcessing', backref='project', cascade='all, delete-orphan')
    images = db.relationship('Image', backref='project', cascade='all, delete-orphan')
    iiif_download_job = db.relationship('IiifDownloadJob', backref='project', cascade='all, delete-orphan', uselist=False)
    batch_transcribe_job = db.relationship('BatchTranscribeJob', backref='project', cascade='all, delete-orphan', uselist=False)

class ProjectSharing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
    shared_at = db.Column(db.DateTime, default=datetime.utcnow)

class Image(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    original = db.Column(db.String(200), nullable=False)
    # The working copy: what a human reads/edits, and what exports use. An
    # automatic transcription fills this in too, but only while a human has
    # never touched it (see human_edited) - once someone edits a page here,
    # re-running OCR on it must not silently clobber their work.
    transcribed_text = db.Column(db.Text)
    # True once a human has explicitly saved transcribed_text (the editor's
    # Save button, or accepting an AI Auto Fix result). From then on, ordinary
    # automatic transcription (single page, batch, override, ...) leaves
    # transcribed_text alone; only the explicit "overwrite with automatic
    # transcription" action may replace it.
    human_edited = db.Column(db.Boolean, nullable=False, default=False)
    # The model's own, unedited output - always overwritten by the next
    # automatic transcription run, and never touched by a human edit. This is
    # what "overwrite with automatic transcription" copies into
    # transcribed_text, and what the transcription/human diff compares against.
    auto_transcribed_text = db.Column(db.Text)
    # Which model produced auto_transcribed_text, and when.
    model_name = db.Column(db.String(100))
    auto_transcribed_at = db.Column(db.DateTime)
    # Physical size of this leaf (mm) and this image's scale (px per mm),
    # from photogrammetry or typed in; scale_source says how it was obtained
    # ('page' = leaf dimensions, 'ruler' = a ruler in the photo, 'manual').
    phys_width_mm = db.Column(db.Float)
    phys_height_mm = db.Column(db.Float)
    px_per_mm = db.Column(db.Float)
    scale_source = db.Column(db.String(10))
    # The measuring segments of the photogrammetry dialog (JSON), so the
    # dialog reopens where the user left it.
    photogrammetry_json = db.deferred(db.Column(db.Text))
    # Last layout analysis (layout_analysis.analyze_layout, JSON, pixels).
    layout_json = db.deferred(db.Column(db.Text))
    layout_analyzed_at = db.Column(db.DateTime)

class Content(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False)
    data = db.Column(db.Text, nullable=False)  # JSON string for dynamic columns

class BatchProcessing(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending, running, completed, canceled, failed
    progress = db.Column(db.Float, default=0.0)
    total_rows = db.Column(db.Integer, default=0)
    processed_rows = db.Column(db.Integer, default=0)
    similarity_threshold = db.Column(db.Float, default=0.0)
    error_message = db.Column(db.Text)
    # Needed to restart the run after a server restart, with the same settings.
    method = db.Column(db.String(10))
    auto_resume_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=db.func.now())
    updated_at = db.Column(db.DateTime, default=db.func.now(), onupdate=db.func.now())

class BulkAiJob(db.Model):
    """Bulk AI autofix over the transcribed text of several projects. The page
    list is rebuilt from project_ids_json (in that order), and `done` pages are
    skipped, so a restarted server continues where the last one stopped."""
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, nullable=False)
    project_ids_json = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending, running, completed, failed, cancelled, interrupted
    done = db.Column(db.Integer, default=0)
    total = db.Column(db.Integer, default=0)
    changed = db.Column(db.Integer, default=0)
    projects = db.Column(db.Integer, default=0)
    skipped = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text)
    auto_resume_count = db.Column(db.Integer, default=0)
    auto_resume_mark = db.Column(db.Integer, default=0)

class IiifDownloadJob(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False, unique=True)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending, running, waiting, completed, failed, cancelled, interrupted
    current_page = db.Column(db.Integer, default=0)
    total_pages = db.Column(db.Integer, default=0)
    start_page = db.Column(db.Integer, default=1)  # 1-based; for resuming
    error_message = db.Column(db.Text)
    # Automatic resume after a server restart. auto_resume_count counts
    # consecutive restarts that resumed this job, auto_resume_mark is the
    # progress value the current run started from; together they tell a job
    # that is making progress from one that keeps killing the server.
    auto_resume_count = db.Column(db.Integer, default=0)
    auto_resume_mark = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=db.func.now())
    updated_at = db.Column(db.DateTime, default=db.func.now(), onupdate=db.func.now())


class BatchTranscribeJob(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False, unique=True)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending/running/completed/failed/cancelled/interrupted
    current_image = db.Column(db.Integer, default=0)
    total_images = db.Column(db.Integer, default=0)
    model_name = db.Column(db.String(100))
    mode = db.Column(db.String(20), default='skip')  # skip/continue/override/range
    # Full option set the job was started with (JSON), so a job interrupted by
    # a restart can be resumed with the same settings and not with defaults.
    options_json = db.Column(db.Text)
    # See IiifDownloadJob for what these two mean.
    auto_resume_count = db.Column(db.Integer, default=0)
    auto_resume_mark = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=db.func.now())
    updated_at = db.Column(db.DateTime, default=db.func.now(), onupdate=db.func.now())

class LayoutJob(db.Model):
    """Layout analysis of a whole manuscript, queued: every page is analysed
    (pages with a current analysis are skipped unless `force`), then the
    pages are grouped into layout types. One worker runs the queue in order
    of id; a restart puts running jobs back in the queue."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False, index=True)
    owner_id = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending/running/completed/failed/cancelled
    force = db.Column(db.Boolean, nullable=False, default=False)
    done = db.Column(db.Integer, default=0)
    total = db.Column(db.Integer, default=0)
    failed_pages = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ModelEvaluation(db.Model):
    """One run of the automatic model selection on one manuscript: a reference
    model (Claude, plain-text prompt) transcribes the sample page, every
    candidate model transcribes it too, and each candidate gets a similarity
    to the reference (Levenshtein, 0-100 %). The latest completed run of a
    project is what the model lists show.

    queued=True: runs from the evaluation queue (one worker, restart puts it
    back in the queue). queued=False: run inline by a "best model for each
    manuscript" transcription job, which redoes it itself after a restart."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('project.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, nullable=False)  # whose Claude key pays
    image_id = db.Column(db.Integer)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending/running/completed/failed/cancelled
    queued = db.Column(db.Boolean, nullable=False, default=True)
    reference_model = db.Column(db.String(100), nullable=False)
    reference_text = db.Column(db.Text)
    # Whether reference_text was taken over from an earlier run on the same
    # page (no API call, no cost) instead of being transcribed now.
    reference_reused = db.Column(db.Boolean, default=False)
    models_json = db.Column(db.Text, nullable=False)    # candidate model ids
    options_json = db.Column(db.Text)                   # repick_page, ...
    best_model = db.Column(db.String(100))
    best_similarity = db.Column(db.Float)
    done = db.Column(db.Integer, default=0)
    total = db.Column(db.Integer, default=0)
    phase = db.Column(db.String(200))
    error_message = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    finished_at = db.Column(db.DateTime)
    results = db.relationship('ModelEvaluationResult', backref='evaluation', cascade='all, delete-orphan', lazy=True)


class ModelEvaluationResult(db.Model):
    """One candidate model's transcription of the sample page, kept whole so
    it can be inspected, and its similarity to the reference."""
    id = db.Column(db.Integer, primary_key=True)
    evaluation_id = db.Column(db.Integer, db.ForeignKey('model_evaluation.id', ondelete='CASCADE'), nullable=False, index=True)
    model_name = db.Column(db.String(100), nullable=False)
    text = db.Column(db.Text)
    similarity = db.Column(db.Float)   # 0-100, None when the model failed
    seconds = db.Column(db.Float)
    error = db.Column(db.Text)


class ClaudeKey(db.Model):
    """A user's Anthropic API key (at most one per user), encrypted at rest.
    The owner can share it: with everyone (share_with_all) or with chosen
    users (ClaudeKeyShare rows)."""
    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, unique=True)
    encrypted_key = db.Column(db.Text, nullable=False)
    key_hint = db.Column(db.String(32))
    share_with_all = db.Column(db.Boolean, nullable=False, default=False)
    # Anthropic has no API for the prepaid balance, so the owner types in the
    # figure shown in the Console; remaining credit is estimated from it.
    credit_balance_usd = db.Column(db.Float)
    credit_balance_set_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ClaudeKeyShare(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    key_id = db.Column(db.Integer, db.ForeignKey('claude_key.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)


class ClaudeUsage(db.Model):
    """One Claude API call: who made it, on which key, what it cost."""
    id = db.Column(db.Integer, primary_key=True)
    key_id = db.Column(db.Integer, db.ForeignKey('claude_key.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = db.Column(db.Integer, nullable=False)
    model = db.Column(db.String(50), nullable=False)
    input_tokens = db.Column(db.Integer, default=0)
    output_tokens = db.Column(db.Integer, default=0)
    cache_read_tokens = db.Column(db.Integer, default=0)
    cache_write_tokens = db.Column(db.Integer, default=0)
    cost_usd = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
