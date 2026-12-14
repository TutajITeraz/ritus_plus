import { useEffect, useRef } from "react";
import { DEFAULT_REFERENCE_MODEL, MODEL_ITEMS, isClaudeModel, isCustomModel } from "./modelLabels";
import { customModelsLoaded, getModelItems } from "./modelList";

// Quality = similarity (0-100 %) of a model's transcription of the
// manuscript's sample page to the reference transcription (see the server's
// model_evaluation.py). Stored per project as project.model_quality.

export const formatQuality = (q) => (q == null ? null : `${Math.round(q)}%`);

// The best model of a quality map, Claude models skipped - transcribing a
// whole manuscript with them costs money, so they are never chosen by default.
export const bestModel = (quality, { excludeClaude = true } = {}) => {
  let best = null;
  Object.entries(quality || {}).forEach(([model, q]) => {
    if (q == null || (excludeClaude && isClaudeModel(model))) return;
    if (!best || q > best.quality) best = { model, quality: q };
  });
  return best;
};

// Mean quality per model over several projects (only projects that were
// compared count). Returns {quality: {model: mean}, counts: {model: n}, evaluated: n}.
export const aggregateQuality = (projects) => {
  const sums = {};
  const counts = {};
  let evaluated = 0;
  (projects || []).forEach((p) => {
    const q = p.model_quality || {};
    if (Object.keys(q).length) evaluated += 1;
    Object.entries(q).forEach(([m, v]) => {
      if (v == null) return;
      sums[m] = (sums[m] || 0) + v;
      counts[m] = (counts[m] || 0) + 1;
    });
  });
  const quality = {};
  Object.keys(sums).forEach((m) => { quality[m] = sums[m] / counts[m]; });
  return { quality, counts, evaluated };
};

export const formatUsd = (usd) =>
  usd == null ? "—" : usd < 0.01 && usd > 0 ? "< $0.01" : `$${usd.toFixed(2)}`;

// Pick the best model as the default once the quality data arrives, unless
// the user has already chosen a model themselves. Returns markTouched().

export const useBestModelDefault = (quality, setModel) => {
  const touched = useRef(false);
  const best = bestModel(quality)?.model;
  useEffect(() => {
    if (best && !touched.current) setModel(best);
  }, [best, setModel]);
  return () => { touched.current = true; };
};

const STORAGE_KEY = "ritus.modelEvaluation.settings";

const loadSettings = () => {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  } catch {
    return null;
  }
};
// knownModels: the local models offered when the settings were saved, so a
// model added later (e.g. a new file in models/custom/) is ticked by default
// instead of being treated as deliberately unticked.
export const saveEvaluationSettings = (settings, items = getModelItems()) => {
  try {
    const knownModels = items.filter((m) => !isClaudeModel(m.value)).map((m) => m.value);
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...settings, knownModels }));
  } catch {
    /* per-viewer convenience only */
  }
};

// The reference model and the models to compare, remembered per browser so
// the "best model for each manuscript" option of Transcribe All uses the same.
export const defaultEvaluationSettings = (items = getModelItems()) => {
  const saved = loadSettings();
  const local = items.filter((m) => !isClaudeModel(m.value)).map((m) => m.value);
  let models = local;
  if (saved?.models) {
    // Settings saved before knownModels existed knew only the built-in list.
    const known = saved.knownModels || MODEL_ITEMS.map((m) => m.value);
    const added = local.filter((m) => !known.includes(m) && !saved.models.includes(m));
    const offered = new Set(items.map((m) => m.value));
    // A custom model whose file was removed would be rejected by the server.
    const kept = saved.models.filter((m) => !isCustomModel(m) || !customModelsLoaded() || offered.has(m));
    models = [...kept, ...added];
  }
  return {
    reference: saved?.reference || DEFAULT_REFERENCE_MODEL,
    models,
    // How the local models run in the comparison
    ignoreEdges: saved?.ignoreEdges ?? true,
    autofix: saved?.autofix ?? true,
    // Manuscripts of at most this many pages are fragments: transcribed
    // directly by the reference model (tagged prompt) instead of compared.
    fragmentMaxPages: saved?.fragmentMaxPages ?? 1,
  };
};

