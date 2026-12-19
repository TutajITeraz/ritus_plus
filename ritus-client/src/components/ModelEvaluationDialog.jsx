import { useEffect, useMemo, useRef, useState } from "react";
import PropTypes from "prop-types";
import {
  Badge,
  Box,
  Button,
  Checkbox,
  CloseButton,
  Dialog,
  HStack,
  Input,
  Portal,
  Progress,
  RadioGroup,
  Spinner,
  Stack,
  Table,
  Text,
} from "@chakra-ui/react";
import { toaster } from "@/components/ui/toaster";
import { SERVER_URL } from "../config";
import {
  cancelModelEvaluation,
  estimateModelEvaluation,
  fetchImages,
  fetchModelEvaluation,
  queueModelEvaluation,
  setModelEvaluationPage,
} from "../apiUtils";
import { isClaudeModel, modelLabel } from "../utils/modelLabels";
import { useModelItems } from "../utils/modelList";
import { useClaudeAvailable } from "../utils/claudeAvailability";
import { defaultEvaluationSettings, formatQuality, saveEvaluationSettings as saveSettings } from "../utils/modelQuality";
import CostEstimate from "./CostEstimate";

/**
 * Automatic model selection: a reference model (Claude) transcribes one
 * representative page of each manuscript, every chosen model transcribes it
 * too, and each model gets its similarity to the reference (0-100 %). Model
 * lists then show that quality and pick the best model by default.
 *
 * Props:
 *   open, onClose
 *   projects         – [{id, name, image_count}] - one or more manuscripts
 *   selectedImageId  – page open in the viewer (single project), one click
 *                      away in the sample page picker
 *   onChanged        – called when a run was queued or finished
 */
const ModelEvaluationDialog = ({ open, onClose, projects, selectedImageId = null, onChanged }) => {
  const single = projects.length === 1 ? projects[0] : null;
  const claudeAvailable = useClaudeAvailable();
  // Rescanned on every open, so a model just dropped into models/custom/ shows up.
  const modelItems = useModelItems(open);
  const referenceModels = useMemo(() => modelItems.filter((m) => isClaudeModel(m.value)), [modelItems]);
  const localModels = useMemo(() => modelItems.filter((m) => !isClaudeModel(m.value)), [modelItems]);
  const initial = useMemo(() => defaultEvaluationSettings(modelItems), [modelItems]);
  const [reference, setReference] = useState(initial.reference);
  const [models, setModels] = useState(initial.models);
  const [repickPage, setRepickPage] = useState(false);
  // "Preview & choose" (single project): the manuscript's pages, loaded when
  // the picker opens, and the one shown in it.
  const [manualPick, setManualPick] = useState(false);
  const [savingPage, setSavingPage] = useState(false);
  const [pageList, setPageList] = useState(null);
  const [pickIndex, setPickIndex] = useState(0);
  const [freshReference, setFreshReference] = useState(false);
  const [ignoreEdges, setIgnoreEdges] = useState(initial.ignoreEdges);
  const [autofix, setAutofix] = useState(initial.autofix);
  const [fragmentMaxPages, setFragmentMaxPages] = useState(initial.fragmentMaxPages);
  // The custom models arrive after the first render: tick the new ones and
  // drop removed ones, as the saved settings would have.
  const prevOffered = useRef(new Set(modelItems.map((m) => m.value)));
  const offeredKey = localModels.map((m) => m.value).join(",");
  useEffect(() => {
    setModels((prev) => {
      const offered = new Set(modelItems.map((m) => m.value));
      const kept = prev.filter((m) => offered.has(m));
      const added = initial.models.filter((m) => !kept.includes(m) && !prevOffered.current.has(m));
      prevOffered.current = offered;
      return [...kept, ...added];
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [offeredKey]);
  const [estimate, setEstimate] = useState(null);
  const [estimateError, setEstimateError] = useState(null);
  const [evaluation, setEvaluation] = useState(null);
  const [starting, setStarting] = useState(false);
  const pollRef = useRef(null);

  const projectIds = useMemo(() => projects.map((p) => p.id), [projects]);
  const candidates = models.filter((m) => m !== reference);
  const active = ["pending", "running"].includes(evaluation?.latest?.status);

  // Single project: the stored comparison, polled while it runs.
  const loadEvaluation = async () => {
    if (!single) return null;
    try {
      const data = await fetchModelEvaluation(single.id);
      setEvaluation(data);
      return data;
    } catch {
      return null;
    }
  };

  useEffect(() => {
    if (!open) return undefined;
    loadEvaluation();
    return () => {
      clearInterval(pollRef.current);
      pollRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, single?.id]);

  // A new manuscript (or reopening) starts without a hand-picked page.
  useEffect(() => {
    setManualPick(false);
    setPageList(null);
  }, [open, single?.id]);

  // Opens the picker on the stored sample page, else the middle page.
  const startManualPick = async () => {
    if (!single) return;
    if (manualPick) {
      setManualPick(false);
      return;
    }
    let list = pageList;
    if (!list) {
      try {
        list = [...(await fetchImages(single.id, { silent: true }))].sort((a, b) => a.id - b.id);
      } catch (e) {
        toaster.create({ title: "Could not load the pages", description: e.message, type: "error", duration: 5000 });
        return;
      }
      setPageList(list);
    }
    if (list.length === 0) return;
    const at = list.findIndex((p) => p.id === evaluation?.sample_page?.image_id);
    setPickIndex(at >= 0 ? at : Math.floor((list.length - 1) / 2));
    setManualPick(true);
  };

  useEffect(() => {
    if (!open || !active) {
      clearInterval(pollRef.current);
      pollRef.current = null;
      return;
    }
    if (pollRef.current) return;
    pollRef.current = setInterval(async () => {
      const data = await loadEvaluation();
      if (data && !["pending", "running"].includes(data.latest?.status)) {
        clearInterval(pollRef.current);
        pollRef.current = null;
        onChanged && onChanged();
      }
    }, 3000);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, active]);

  // Cost estimate, refreshed when the settings change.
  useEffect(() => {
    if (!open || projectIds.length === 0) return undefined;
    let cancelled = false;
    const t = setTimeout(() => {
      estimateModelEvaluation({
        project_ids: projectIds,
        reference_model: reference,
        models: candidates,
        purpose: "evaluate",
        repick_page: repickPage,
        fresh_reference: freshReference,
        fragment_max_pages: fragmentMaxPages,
      })
        .then((e) => { if (!cancelled) { setEstimate(e); setEstimateError(null); } })
        .catch((e) => { if (!cancelled) setEstimateError(e.message); });
    }, 250);
    return () => { cancelled = true; clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, projectIds.join(","), reference, candidates.join(","), repickPage, freshReference, fragmentMaxPages]);

  const toggleModel = (model, checked) =>
    setModels((prev) => (checked ? [...prev, model] : prev.filter((m) => m !== model)));

  const handleStart = async () => {
    setStarting(true);
    saveSettings({ reference, models, ignoreEdges, autofix, fragmentMaxPages });
    try {
      const res = await queueModelEvaluation({
        project_ids: projectIds,
        reference_model: reference,
        models: candidates,
        autofix,
        ignore_edges: ignoreEdges,
        fragment_max_pages: fragmentMaxPages,
        repick_page: repickPage,
        fresh_reference: freshReference,
      });
      const queued = res.queued || [];
      const skipped = res.skipped || [];
      toaster.create({
        title: queued.length ? "Model comparison started" : "Nothing was started",
        description: queued.length
          ? `${queued.length} manuscript(s) queued; they are compared one at a time in the background.`
          : skipped.map((s) => `${s.name}: ${s.reason}`).join("; "),
        type: queued.length ? "success" : "warning",
        duration: 6000,
      });
      if (queued.length && skipped.length) {
        toaster.create({
          title: `Skipped ${skipped.length} manuscript(s)`,
          description: skipped.map((s) => `${s.name}: ${s.reason}`).join("; "),
          type: "info",
          duration: 10000,
        });
      }
      onChanged && onChanged();
      if (single) await loadEvaluation();
      else onClose();
    } catch (e) {
      toaster.create({ title: "Could not start the comparison", description: e.message, type: "error", duration: 8000 });
    } finally {
      setStarting(false);
    }
  };

  // Store the page shown in the picker as the manuscript's sample page.
  const handleUsePage = async (page) => {
    setSavingPage(true);
    try {
      await setModelEvaluationPage(single.id, page.id);
      setRepickPage(false);
      await loadEvaluation();
      setManualPick(false);
    } catch (e) {
      toaster.create({ title: "Could not set the sample page", description: e.message, type: "error", duration: 6000 });
    } finally {
      setSavingPage(false);
    }
  };

  const handleCancel = async () => {
    try {
      await cancelModelEvaluation(projectIds);
      await loadEvaluation();
      onChanged && onChanged();
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const openDiff = (text) => {
    const ref = evaluation?.latest?.reference_text || evaluation?.last_completed?.reference_text || "";
    const params = new URLSearchParams();
    params.set("a", ref);
    params.set("b", text || "");
    window.open(`${SERVER_URL}/levenshtein-diff.html#${params.toString()}`, "ritus-model-diff", "width=1100,height=800");
  };

  const shown = evaluation?.latest?.status === "completed" || !evaluation?.last_completed
    ? evaluation?.latest
    : evaluation?.last_completed;
  const sample = evaluation?.sample_page;
  const needsKey = estimate ? estimate.claude_calls > 0 : true;
  const blockedByKey = claudeAvailable === false && needsKey;

  return (
    <Dialog.Root open={open} onOpenChange={(e) => !e.open && onClose()} size="lg" scrollBehavior="inside">
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <Dialog.Title>
                Automatic model selection
                {single ? `: ${single.name}` : ` (${projects.length} manuscripts)`}
              </Dialog.Title>
              <Dialog.CloseTrigger asChild>
                <CloseButton size="sm" />
              </Dialog.CloseTrigger>
            </Dialog.Header>
            <Dialog.Body>
              <Stack gap={5}>
                <Text fontSize="sm" color="gray.600">
                  One representative page from the middle of each manuscript (a full,
                  ordinary page - not a calendar or a half-empty page) is transcribed by
                  the reference model as plain text, then by every model you tick below.
                  Each model gets its similarity to the reference (Levenshtein, 100% =
                  identical; markup, case, punctuation, u/v and i/j are ignored). Model
                  lists then show that quality and choose the best model by default.
                </Text>

                {single && (
                  <EvaluationStatus
                    evaluation={evaluation}
                    shown={shown}
                    sample={sample}
                    onOpenDiff={openDiff}
                    manualPick={manualPick}
                    onManualPick={startManualPick}
                    picker={manualPick && pageList?.length > 0 && (
                      <SamplePagePicker
                        pages={pageList}
                        index={pickIndex}
                        onIndex={setPickIndex}
                        viewerImageId={selectedImageId}
                        sampleImageId={sample?.image_id ?? null}
                        locked={active}
                        saving={savingPage}
                        onUse={handleUsePage}
                        onClose={() => setManualPick(false)}
                      />
                    )}
                  />
                )}

                <Stack gap={2}>
                  <Text fontWeight="bold">Reference model</Text>
                  <RadioGroup.Root value={reference} onValueChange={(d) => setReference(d.value)}>
                    <HStack gap={6}>
                      {referenceModels.map((m) => (
                        <RadioGroup.Item key={m.value} value={m.value}>
                          <RadioGroup.ItemHiddenInput />
                          <RadioGroup.ItemIndicator />
                          <RadioGroup.ItemText>{m.label}</RadioGroup.ItemText>
                        </RadioGroup.Item>
                      ))}
                    </HStack>
                  </RadioGroup.Root>
                  <Text fontSize="xs" color="gray.500">
                    Uses a separate plain-text prompt: no rubric/function tags and nothing
                    added from the model's own knowledge. Needs a Claude API key (Settings).
                    A reference already made for the same page is reused at no cost.
                  </Text>
                </Stack>

                <Stack gap={2}>
                  <HStack justify="space-between">
                    <Text fontWeight="bold">Models to compare ({candidates.length})</Text>
                    <HStack gap={3} fontSize="xs" color="gray.500">
                      <Text as="span" cursor="pointer" textDecoration="underline"
                        onClick={() => setModels(localModels.map((m) => m.value))}>
                        all local
                      </Text>
                      <Text as="span" cursor="pointer" textDecoration="underline" onClick={() => setModels([])}>
                        none
                      </Text>
                    </HStack>
                  </HStack>
                  <Box display="grid" gridTemplateColumns={{ base: "1fr", md: "1fr 1fr" }} gap={1}>
                    {modelItems.filter((m) => m.value !== reference).map((m) => (
                      <Checkbox.Root
                        key={m.value}
                        size="sm"
                        checked={models.includes(m.value)}
                        disabled={isClaudeModel(m.value) && claudeAvailable === false}
                        onCheckedChange={(e) => toggleModel(m.value, !!e.checked)}
                      >
                        <Checkbox.HiddenInput />
                        <Checkbox.Control>
                          <Checkbox.Indicator />
                        </Checkbox.Control>
                        <Checkbox.Label>
                          {m.label}
                          {evaluation?.model_quality?.[m.value] != null && (
                            <Text as="span" fontSize="xs" color="gray.500" ml={2}>
                              {formatQuality(evaluation.model_quality[m.value])}
                            </Text>
                          )}
                        </Checkbox.Label>
                      </Checkbox.Root>
                    ))}
                  </Box>
                  <Text fontSize="xs" color="gray.500">
                    Local models cost nothing but take from a few seconds to a minute each.
                    Claude models are compared too when ticked, but are never chosen as the
                    default (they would bill every page of the manuscript).
                  </Text>
                </Stack>

                <Stack gap={2}>
                  <Text fontWeight="bold">Local models in the comparison</Text>
                  <CheckboxRow checked={ignoreEdges} onChange={setIgnoreEdges}
                    label="Ignore lines touching edges" />
                  <CheckboxRow checked={autofix} onChange={setAutofix}
                    label="Automatically find and replace common mistakes"
                    hint="Scored as they would transcribe the manuscript. AI correction is not used in the comparison." />
                </Stack>

                <Stack gap={1}>
                  <Text fontWeight="bold">Fragments</Text>
                  <HStack gap={2}>
                    <Text fontSize="sm">Manuscripts of up to</Text>
                    <Input
                      type="number"
                      size="xs"
                      width="60px"
                      min={0}
                      value={fragmentMaxPages}
                      onChange={(e) => setFragmentMaxPages(Math.max(0, parseInt(e.target.value, 10) || 0))}
                    />
                    <Text fontSize="sm">page(s) are fragments.</Text>
                  </HStack>
                  <Text fontSize="xs" color="gray.500">
                    A fragment's untranscribed pages get the reference model's own transcription
                    (with rubric/function tags) after the comparison. With "Choose the best model
                    for each manuscript" fragments are not compared at all - the reference model
                    transcribes them directly. 0 = no fragments.
                  </Text>
                </Stack>

                <Stack gap={2}>
                  <Text fontWeight="bold">Sample page</Text>
                  <CheckboxRow
                    checked={repickPage}
                    onChange={setRepickPage}
                    label={single ? "Choose the sample page again" : "Choose the sample pages again"}
                    hint="Off: the page chosen last time is kept, so earlier results stay comparable and the reference is reused."
                  />
                  <CheckboxRow
                    checked={freshReference}
                    onChange={setFreshReference}
                    label="Transcribe the reference again"
                    hint="Only needed if the reference prompt or model changed. Costs a Claude call per manuscript."
                  />
                </Stack>

                <CostEstimate estimate={estimate} error={estimateError} />
                {blockedByKey && (
                  <Text fontSize="sm" color="red.600">
                    No Claude API key is available - add one (or ask for a shared one) in Settings.
                  </Text>
                )}
              </Stack>
            </Dialog.Body>
            <Dialog.Footer>
              <Button variant="outline" onClick={onClose}>Close</Button>
              {single && active ? (
                <Button colorPalette="red" variant="subtle" onClick={handleCancel}>Stop comparison</Button>
              ) : (
                <Button
                  colorPalette="purple"
                  onClick={handleStart}
                  loading={starting}
                  disabled={candidates.length === 0 || blockedByKey}
                >
                  {single ? "Compare models" : `Compare models (${projects.length})`}
                </Button>
              )}
            </Dialog.Footer>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );
};

const CheckboxRow = ({ checked, onChange, label, hint, disabled = false }) => (
  <Stack gap={0}>
    <Checkbox.Root checked={checked} disabled={disabled} onCheckedChange={(e) => onChange(!!e.checked)}>
      <Checkbox.HiddenInput />
      <Checkbox.Control>
        <Checkbox.Indicator />
      </Checkbox.Control>
      <Checkbox.Label>{label}</Checkbox.Label>
    </Checkbox.Root>
    {hint && <Text fontSize="xs" color="gray.500" pl="6">{hint}</Text>}
  </Stack>
);

const openPage = (url) => url && window.open(url, "_blank", "noopener");

/** Page thumbnail; click opens the full image. Falls back to the full image
 *  when the thumbnail is missing. */
const PageThumb = ({ thumbnail, original, name, maxH = "220px" }) => {
  const [src, setSrc] = useState(thumbnail || original);
  useEffect(() => setSrc(thumbnail || original), [thumbnail, original]);
  return (
    <Box
      as="img"
      src={src}
      alt={name}
      maxH={maxH}
      maxW="100%"
      objectFit="contain"
      borderWidth="1px"
      borderRadius="sm"
      cursor="zoom-in"
      title="Open the full page"
      onError={() => src !== original && setSrc(original)}
      onClick={() => openPage(original)}
    />
  );
};

/** Browse the manuscript's pages to choose the sample page by hand. */
const SamplePagePicker = ({ pages, index, onIndex, viewerImageId, sampleImageId, locked, saving, onUse, onClose }) => {
  const page = pages[index];
  const viewerIndex = viewerImageId ? pages.findIndex((p) => p.id === viewerImageId) : -1;
  const go = (i) => onIndex(Math.min(pages.length - 1, Math.max(0, i)));
  return (
    <Stack gap={2} borderWidth="1px" borderRadius="md" p={2} bg="gray.50" _dark={{ bg: "gray.800" }}>
      <HStack justify="space-between" wrap="wrap" gap={2}>
        <HStack gap={1}>
          <Button size="2xs" variant="outline" disabled={index <= 0} onClick={() => go(index - 1)}>‹ previous</Button>
          <Input
            type="number"
            size="2xs"
            width="64px"
            min={1}
            max={pages.length}
            value={index + 1}
            onChange={(e) => go((parseInt(e.target.value, 10) || 1) - 1)}
          />
          <Text fontSize="xs" color="gray.500">of {pages.length}</Text>
          <Button size="2xs" variant="outline" disabled={index >= pages.length - 1} onClick={() => go(index + 1)}>next ›</Button>
        </HStack>
        <HStack gap={1}>
          {viewerIndex >= 0 && viewerIndex !== index && (
            <Button size="2xs" variant="ghost" onClick={() => go(viewerIndex)}>page open in viewer</Button>
          )}
          <Button size="2xs" variant="ghost" onClick={onClose}>close</Button>
        </HStack>
      </HStack>
      <HStack align="start" gap={3}>
        <PageThumb thumbnail={page.thumbnail} original={page.original} name={page.name} />
        <Stack gap={1} fontSize="xs">
          <Text fontWeight="bold">{page.name}</Text>
          <Text color="gray.500">
            {page.line_count ? `${page.line_count} transcribed line(s)` : "not transcribed yet"}
          </Text>
          <Button size="2xs" variant="outline" onClick={() => openPage(page.original)}>view</Button>
          {page.id === sampleImageId ? (
            <Badge colorPalette="purple" size="sm" alignSelf="start">current sample page</Badge>
          ) : (
            <>
              <Button size="2xs" colorPalette="purple" loading={saving} disabled={locked}
                onClick={() => onUse(page)}>
                use this page
              </Button>
              <Text color="gray.500" maxW="200px">
                {locked
                  ? "A comparison is running - the sample page can be changed when it ends."
                  : "Becomes the manuscript's sample page for the next comparison."}
              </Text>
            </>
          )}
        </Stack>
      </HStack>
    </Stack>
  );
};

const EvaluationStatus = ({ evaluation, shown, sample, onOpenDiff, manualPick, onManualPick, picker }) => {
  if (!evaluation) return <Spinner size="sm" />;
  const latest = evaluation.latest;
  const running = ["pending", "running"].includes(latest?.status);
  return (
    <Stack gap={2} borderWidth="1px" borderRadius="md" p={3}>
      <HStack justify="space-between" align="start" gap={2}>
        <Text fontSize="sm">
          <strong>Sample page:</strong>{" "}
          {sample
            ? `${sample.name} (page ${sample.page_number} of ${sample.page_count}, ${sample.source === "manual" ? "chosen by hand" : "chosen automatically"})`
            : "not chosen yet - it is chosen when the comparison starts"}
        </Text>
        <HStack gap={1} flexShrink={0}>
          <Button size="2xs" variant="outline" onClick={onManualPick}>
            {manualPick ? "▾ preview & choose" : "▸ preview & choose"}
          </Button>
          {sample?.original && (
            <Button size="2xs" variant="ghost" onClick={() => openPage(sample.original)}>view</Button>
          )}
        </HStack>
      </HStack>
      {picker}
      {running && (
        <Stack gap={1}>
          <Text fontSize="sm" color="purple.600">
            {latest.status === "pending" ? "Waiting in the queue…" : latest.phase || "Comparing…"}
          </Text>
          <Progress.Root value={latest.total ? Math.round((latest.done / latest.total) * 100) : null} maxW="sm" size="sm">
            <HStack gap={3}>
              <Progress.Track flex="1"><Progress.Range /></Progress.Track>
              <Progress.ValueText>{latest.done}/{latest.total || "?"}</Progress.ValueText>
            </HStack>
          </Progress.Root>
        </Stack>
      )}
      {latest?.status === "failed" && (
        <Text fontSize="sm" color="red.600">Last comparison failed: {latest.error_message}</Text>
      )}
      {latest?.status === "cancelled" && (
        <Text fontSize="sm" color="orange.600">Last comparison was stopped.</Text>
      )}
      {shown?.results?.length > 0 && (
        <>
          <Text fontSize="sm">
            Results of {new Date(shown.finished_at || shown.created_at).toLocaleString()} on page{" "}
            {shown.image_name}, reference {modelLabel(shown.reference_model)}
            {shown.reference_reused && " (reused)"}:
          </Text>
          <Table.Root size="sm">
            <Table.Header>
              <Table.Row>
                <Table.ColumnHeader>Model</Table.ColumnHeader>
                <Table.ColumnHeader textAlign="end">Quality</Table.ColumnHeader>
                <Table.ColumnHeader textAlign="end">Time</Table.ColumnHeader>
                <Table.ColumnHeader />
              </Table.Row>
            </Table.Header>
            <Table.Body>
              {shown.results.map((r) => (
                <Table.Row key={r.model_name}>
                  <Table.Cell>
                    {modelLabel(r.model_name)}
                    {r.model_name === evaluation.model_eval?.best_model && (
                      <Badge ml={2} colorPalette="green" size="sm">best</Badge>
                    )}
                    {r.error && <Text fontSize="xs" color="red.600">{r.error}</Text>}
                  </Table.Cell>
                  <Table.Cell textAlign="end">{formatQuality(r.similarity) ?? "—"}</Table.Cell>
                  <Table.Cell textAlign="end" color="gray.500">{r.seconds != null ? `${r.seconds}s` : ""}</Table.Cell>
                  <Table.Cell textAlign="end">
                    {r.text != null && (
                      <Button size="2xs" variant="ghost" onClick={() => onOpenDiff(r.text)}
                        title="Open the reference and this model's text in the comparator">
                        diff
                      </Button>
                    )}
                  </Table.Cell>
                </Table.Row>
              ))}
            </Table.Body>
          </Table.Root>
          {Object.keys(evaluation.model_quality || {}).length > shown.results.length && (
            <Text fontSize="xs" color="gray.500">
              Model lists also keep the results of earlier comparisons on the same page.
            </Text>
          )}
        </>
      )}
    </Stack>
  );
};

ModelEvaluationDialog.propTypes = {
  open: PropTypes.bool.isRequired,
  onClose: PropTypes.func.isRequired,
  projects: PropTypes.array.isRequired,
  selectedImageId: PropTypes.number,
  onChanged: PropTypes.func,
};

export default ModelEvaluationDialog;
