// Model id -> human-readable label. MODEL_ITEMS below is the one list every
// model dropdown is built from (via ModelSelect).
export const MODEL_LABELS = {
  "Tridis_Medieval_EarlyModern.mlmodel": "Tridis Medieval EarlyModern",
  "cremma-generic-1.0.1.mlmodel": "Cremma Generic 1.0.1",
  "ManuMcFondue.mlmodel": "ManuMcFondue",
  "catmus-medieval.mlmodel": "Catmus Medieval",
  "catmus-print-fondue-large.mlmodel": "CATMUS Print Model",
  "McCATMuS_nfd_nofix_V1.mlmodel": "McCATMuS (16th-21st c. Polyglot)",
  "lectaurep_base.mlmodel": "LECTAUREP (French Admin)",
  "peraire2_ft_MMCFR.mlmodel": "Lucien Peraire (French Handwriting)",
  "german_handwriting.mlmodel": "German Handwriting",
  "en_best.mlmodel": "Modern English Print",
  "TrOCR_Manicule_2026_Latin_Medieval": "TrOCR Manicule (Latin Medieval HTR)",
  "claude-sonnet-5-5": "Claude Sonnet 5.5 (API)",
  "claude-opus-5-5": "Claude Opus 5.5 (API)",
};

// Custom models are whatever .mlmodel files the server finds in
// models/custom/; their id is "custom/<file name>" (see utils/modelList.js).
export const CUSTOM_PREFIX = "custom/";
export const isCustomModel = (modelName) => typeof modelName === "string" && modelName.startsWith(CUSTOM_PREFIX);
const customModelLabel = (modelName) =>
  `${modelName.slice(CUSTOM_PREFIX.length).replace(/\.mlmodel$/i, "")} (custom)`;

export const modelLabel = (modelName) =>
  MODEL_LABELS[modelName] || (isCustomModel(modelName) ? customModelLabel(modelName) : modelName);

// Claude models read the whole page in one API call and return finished,
// tagged text, so the line-pipeline options (edges, columns, red threshold,
// find/replace, AI correct) do not apply to them.
export const isClaudeModel = (modelName) => typeof modelName === "string" && modelName.startsWith("claude-");

// Every built-in transcription model, in dropdown order. Dropdowns use
// useModelItems() (utils/modelList.js), which adds the server's custom models.
export const MODEL_ITEMS = Object.entries(MODEL_LABELS).map(([value, label]) => ({ value, label }));

export const DEFAULT_MODEL = "TrOCR_Manicule_2026_Latin_Medieval";

// model_name of a "Choose the best model for each manuscript" run.
export const AUTO_MODEL = "auto";

// Reference model of the automatic model selection (Claude, plain-text prompt).
export const DEFAULT_REFERENCE_MODEL = "claude-opus-5-5";
