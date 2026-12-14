import { useEffect, useState } from "react";
import { fetchAvailableModels } from "../apiUtils";
import { MODEL_ITEMS, isClaudeModel } from "./modelLabels";

// The full model list: the built-in models plus the custom ones the server
// finds in models/custom/ (any .mlmodel file dropped there, no config). The
// list is fetched once per page load and shared by every dropdown; reopening
// a dialog refreshes it, so a newly added file shows up without a reload.
let customItems = [];
let loaded = false;
let pending = null;
const listeners = new Set();

// Built-in local models, then custom ones, then Claude.
const buildItems = () => [
  ...MODEL_ITEMS.filter((m) => !isClaudeModel(m.value)),
  ...customItems,
  ...MODEL_ITEMS.filter((m) => isClaudeModel(m.value)),
];
let items = buildItems();

export const getModelItems = () => items;
// Whether the custom models have been fetched (until then a saved custom
// model cannot be told apart from one whose file was removed).
export const customModelsLoaded = () => loaded;

export const refreshModelItems = () => {
  if (!pending) {
    pending = fetchAvailableModels()
      .then((data) => {
        customItems = (data.custom || []).map((m) => ({ value: m.id, label: m.label }));
        loaded = true;
        items = buildItems();
        listeners.forEach((listener) => listener(items));
      })
      .catch(() => {})
      .finally(() => { pending = null; });
  }
  return pending;
};

/** Every transcription model ({value, label}), custom ones included. */
export const useModelItems = (refreshKey = null) => {
  const [value, setValue] = useState(items);
  useEffect(() => {
    listeners.add(setValue);
    setValue(items);
    return () => listeners.delete(setValue);
  }, []);
  useEffect(() => {
    if (!loaded || refreshKey) refreshModelItems();
  }, [refreshKey]);
  return value;
};
