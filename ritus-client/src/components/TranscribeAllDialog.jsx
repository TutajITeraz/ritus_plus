import { useEffect, useMemo, useState } from "react";
import {
  Button,
  Dialog,
  Portal,
  CloseButton,
  Stack,
  Text,
  RadioGroup,
  HStack,
  Checkbox,
} from "@chakra-ui/react";
import { toaster } from "@/components/ui/toaster";
import { startBatchTranscribeAll } from "../apiUtils";
import RedSensitivityControl from "./RedSensitivityControl";
import ColumnSensitivitySlider from "./ColumnSensitivitySlider";
import ClaudeModelNote from "./ClaudeModelNote";
import { isClaudeModel, modelLabel, AUTO_MODEL, DEFAULT_MODEL } from "../utils/modelLabels";
import { estimateModelEvaluation } from "../apiUtils";
import ModelSelect from "./ModelSelect";
import CostEstimate from "./CostEstimate";
import { aggregateQuality, defaultEvaluationSettings, formatQuality } from "../utils/modelQuality";
import { useModelItems } from "../utils/modelList";
import {
  DEFAULT_RED_SENSITIVITY,
  sensitivityToThreshold,
} from "../utils/redSensitivity";
import {
  DEFAULT_COLUMN_SENSITIVITY,
  sensitivityToColumnGapRatio,
} from "../utils/columnSensitivity";


/**
 * TranscribeAllDialog
 *
 * Props:
 *   projects        – array of project objects with image_count > 0 (owned only,
 *                      pass a filtered subset to scope the run to a selection)
 *   onJobsStarted   – callback after jobs are fired (receives array of project IDs)
 *   triggerLabel    – text for the trigger button (default "Transcribe All")
 *   dialogTitle     – text for the dialog title (default "Transcribe All Projects")
 */
const TranscribeAllDialog = ({
  projects,
  onJobsStarted,
  triggerLabel = "Transcribe All",
  dialogTitle = "Transcribe All Projects",
}) => {
  const [open, setOpen] = useState(false);
  // Default: every manuscript is transcribed with its own best model.
  const [model, setModel] = useState(AUTO_MODEL);
  const isAuto = model === AUTO_MODEL;
  const isClaude = isClaudeModel(model);
  const [fallbackModel, setFallbackModel] = useState(DEFAULT_MODEL);
  const [reevaluate, setReevaluate] = useState(false);
  const [estimate, setEstimate] = useState(null);
  const [estimateError, setEstimateError] = useState(null);
  const [mode, setMode] = useState("skip");
  const [addPageBreak, setAddPageBreak] = useState(true);
  const [enhancedMultiColumn, setEnhancedMultiColumn] = useState(false);
  const [autofixErrors, setAutofixErrors] = useState(true);
  const [aiCorrect, setAiCorrect] = useState(false);
  const [redSensitivity, setRedSensitivity] = useState(DEFAULT_RED_SENSITIVITY);
  const [redAuto, setRedAuto] = useState(true);
  const [columnSensitivity, setColumnSensitivity] = useState(DEFAULT_COLUMN_SENSITIVITY);
  const [includeCompleted, setIncludeCompleted] = useState(false);
  const [isStarting, setIsStarting] = useState(false);

  const eligible = (projects || []).filter((p) => p.image_count > 0);
  // Fully transcribed = every downloaded page already has text. These are the
  // projects "override" exists for; in skip/continue they would be no-ops.
  const fullyTranscribed = eligible.filter(
    (p) => (p.transcribed_count || 0) >= p.image_count
  );
  const isOverride = mode === "override";
  // Override always re-does finished manuscripts - that is the whole point of
  // the mode, so the checkbox is forced on and disabled there.
  const effectiveIncludeCompleted = isOverride || includeCompleted;
  const willStartCount = effectiveIncludeCompleted
    ? eligible.length
    : eligible.length - fullyTranscribed.length;

  // Mean quality per model over the manuscripts that were compared.
  const { quality, counts, evaluated } = useMemo(() => aggregateQuality(eligible), [eligible]);
  const qualityHint = useMemo(() => {
    const h = {};
    Object.entries(quality).forEach(([m, q]) => {
      h[m] = `avg ${formatQuality(q)}${counts[m] < eligible.length ? ` (${counts[m]}/${eligible.length})` : ""}`;
    });
    return h;
  }, [quality, counts, eligible.length]);
  const autoItem = useMemo(() => [{
    value: AUTO_MODEL,
    label: "Choose the best model for each manuscript",
    description: `${evaluated}/${eligible.length} compared`,
  }], [evaluated, eligible.length]);
  const modelItems = useModelItems(open);
  // open: re-read the saved settings each time the dialog opens.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const evalSettings = useMemo(() => defaultEvaluationSettings(modelItems), [open, modelItems]);
  const targetIds = (effectiveIncludeCompleted ? eligible : eligible.filter((p) => !fullyTranscribed.includes(p)))
    .map((p) => p.id);

  useEffect(() => {
    if (!open || !isAuto || targetIds.length === 0) { setEstimate(null); return undefined; }
    let cancelled = false;
    estimateModelEvaluation({
      project_ids: targetIds,
      reference_model: evalSettings.reference,
      models: evalSettings.models,
      purpose: "auto_transcribe",
      reevaluate,
      mode,
      fragment_max_pages: evalSettings.fragmentMaxPages,
    })
      .then((e) => { if (!cancelled) { setEstimate(e); setEstimateError(null); } })
      .catch((e) => { if (!cancelled) setEstimateError(e.message); });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, isAuto, reevaluate, mode, targetIds.join(",")]);

  const handleStart = async () => {
    if (willStartCount === 0) return;
    setIsStarting(true);
    try {
      // One request for all projects. Firing one POST per project in parallel
      // used to overload SQLite and turn partial failures into a silent no-op.
      const result = await startBatchTranscribeAll({
        modelName: model,
        mode,
        ignoreEdges: true,
        addPageBreak,
        redThreshold: sensitivityToThreshold(redSensitivity),
        redAuto: !isClaude && redAuto,
        enhancedMultiColumn,
        columnGapRatio: sensitivityToColumnGapRatio(columnSensitivity),
        autofixErrors: !isClaude && autofixErrors,
        aiCorrect: !isClaude && aiCorrect,
        includeCompleted: effectiveIncludeCompleted,
        // Always name the projects: the server would otherwise run every
        // owned project, not just the ones this dialog was given.
        projectIds: eligible.map((p) => p.id),
        autoEval: isAuto
          ? {
              reference_model: evalSettings.reference,
              models: evalSettings.models,
              fallback_model: fallbackModel,
              reevaluate,
              ignore_edges: evalSettings.ignoreEdges,
              autofix: evalSettings.autofix,
              fragment_max_pages: evalSettings.fragmentMaxPages,
            }
          : null,
      });
      setOpen(false);
      const started = result.started || [];
      const skipped = result.skipped || [];

      if (started.length > 0) {
        toaster.create({
          title: "Transcription started",
          description: `Started batch transcription for ${started.length} project(s). One project runs at a time; the rest wait in the queue.`,
          type: "success",
          duration: 5000,
        });
        onJobsStarted && onJobsStarted(started.map((p) => p.id));
      } else {
        toaster.create({
          title: "Nothing was started",
          description: skipped.length
            ? `All ${skipped.length} project(s) were skipped — see the reasons below.`
            : "No projects matched.",
          type: "warning",
          duration: 6000,
        });
      }

      if (skipped.length > 0) {
        // Report the server's actual reason per project rather than a bare
        // list of names, so a stuck or empty project is obvious.
        toaster.create({
          title: `Skipped ${skipped.length} project(s)`,
          description: skipped
            .map((p) => `${p.name}: ${p.reason}`)
            .join("; "),
          type: "info",
          duration: 10000,
        });
      }
    } catch (e) {
      toaster.create({
        title: "Could not start transcriptions",
        description: e.message,
        type: "error",
        duration: 8000,
      });
    } finally {
      setIsStarting(false);
    }
  };

  return (
    <Dialog.Root open={open} onOpenChange={(e) => setOpen(e.open)}>
      <Dialog.Trigger asChild>
        <Button variant="solid" colorPalette="purple" size="sm">
          {triggerLabel}
        </Button>
      </Dialog.Trigger>
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <Dialog.Title>{dialogTitle}</Dialog.Title>
              <Dialog.CloseTrigger asChild>
                <CloseButton size="sm" />
              </Dialog.CloseTrigger>
            </Dialog.Header>
            <Dialog.Body>
              <Stack spacing={5}>
                <Stack spacing={1}>
                  <Text fontSize="sm" color="gray.600">
                    <strong>{eligible.length}</strong> project(s) have downloaded
                    images, of which <strong>{fullyTranscribed.length}</strong>{" "}
                    are already fully transcribed. This run will start{" "}
                    <strong>{willStartCount}</strong> of them. You can close the
                    browser — jobs continue in the background.
                  </Text>
                  <Text fontSize="xs" color="gray.500">
                    Projects are transcribed one at a time; the rest wait in the
                    queue. Use Stop All on the projects page to cancel everything.
                  </Text>
                </Stack>

                <Stack spacing={2}>
                  <Text fontWeight="bold">Model</Text>
                  <ModelSelect
                    value={model}
                    onChange={setModel}
                    quality={quality}
                    qualityHint={qualityHint}
                    extraItems={autoItem}
                  />
                  {isAuto && (
                    <Stack gap={2} pl={3} borderLeftWidth="2px" borderColor="purple.200">
                      <Text fontSize="xs" color="gray.600">
                        Manuscripts already compared (Auto model selection) are transcribed with
                        their best model. The others are compared first - {modelLabel(evalSettings.reference)}{" "}
                        transcribes a sample page as the reference, {evalSettings.models.length} model(s)
                        are scored against it (as last set in Auto model selection) - and then
                        transcribed with the winner. Claude models are never chosen.
                      </Text>
                      <Text fontSize="xs" color="gray.600">
                        Fragments (up to {evalSettings.fragmentMaxPages} page(s)) are not compared:{" "}
                        {modelLabel(evalSettings.reference)} transcribes them directly, with rubric and
                        function tags. Comparison settings: {evalSettings.ignoreEdges ? "ignore edge lines" : "keep edge lines"},{" "}
                        {evalSettings.autofix ? "find & replace on" : "find & replace off"} - change them in Auto model selection.
                      </Text>
                      <Stack gap={1}>
                        <Text fontSize="sm" fontWeight="medium">Fallback model</Text>
                        <Text fontSize="xs" color="gray.500">
                          Used when a manuscript cannot be compared (no API key, no credit, the
                          comparison failed).
                        </Text>
                        <ModelSelect
                          value={fallbackModel}
                          onChange={setFallbackModel}
                          quality={quality}
                          qualityHint={qualityHint}
                          includeClaude={false}
                          size="sm"
                        />
                      </Stack>
                      <Checkbox.Root size="sm" checked={reevaluate} onCheckedChange={(e) => setReevaluate(!!e.checked)}>
                        <Checkbox.HiddenInput />
                        <Checkbox.Control>
                          <Checkbox.Indicator />
                        </Checkbox.Control>
                        <Checkbox.Label>Compare again also where a comparison already exists</Checkbox.Label>
                      </Checkbox.Root>
                      <CostEstimate estimate={estimate} error={estimateError} title="Estimated Claude cost of the comparisons" />
                    </Stack>
                  )}
                </Stack>

                <Stack spacing={2}>
                  <Text fontWeight="bold">Mode</Text>
                  <RadioGroup.Root
                    value={mode}
                    onValueChange={(d) => setMode(d.value)}
                  >
                    <Stack spacing={2}>
                      <HStack>
                        <RadioGroup.Item value="skip">
                          <RadioGroup.ItemHiddenInput />
                          <RadioGroup.ItemIndicator />
                          <RadioGroup.ItemText>
                            Skip already transcribed pages (default)
                          </RadioGroup.ItemText>
                        </RadioGroup.Item>
                      </HStack>
                      <HStack>
                        <RadioGroup.Item value="continue">
                          <RadioGroup.ItemHiddenInput />
                          <RadioGroup.ItemIndicator />
                          <RadioGroup.ItemText>
                            Continue from first untranscribed page
                          </RadioGroup.ItemText>
                        </RadioGroup.Item>
                      </HStack>
                      <HStack>
                        <RadioGroup.Item value="override">
                          <RadioGroup.ItemHiddenInput />
                          <RadioGroup.ItemIndicator />
                          <RadioGroup.ItemText>
                            Override — re-transcribe everything
                          </RadioGroup.ItemText>
                        </RadioGroup.Item>
                      </HStack>
                    </Stack>
                  </RadioGroup.Root>
                  {isOverride && (
                    <Text fontSize="xs" color="orange.600">
                      Every page of every project is re-transcribed, including the{" "}
                      {fullyTranscribed.length} already-finished project(s). Pages a
                      human has manually edited keep that edit — only the automatic
                      (model) copy of those pages is refreshed; use "Overwrite with
                      automatic" on a page to replace a manual edit on purpose.
                    </Text>
                  )}
                </Stack>

                <Stack>
                  <Checkbox.Root
                    checked={effectiveIncludeCompleted}
                    disabled={isOverride}
                    onCheckedChange={(e) => setIncludeCompleted(e.checked)}
                  >
                    <Checkbox.HiddenInput />
                    <Checkbox.Control>
                      <Checkbox.Indicator />
                    </Checkbox.Control>
                    <Checkbox.Label>
                      Include projects that are already fully transcribed
                    </Checkbox.Label>
                  </Checkbox.Root>
                  <Text fontSize="xs" color="gray.600" pl="6">
                    {isOverride
                      ? "Always on in Override mode."
                      : "Off by default: in Skip and Continue mode a finished project has nothing left to do."}
                  </Text>
                </Stack>

                <Stack>
                  <Checkbox.Root checked={addPageBreak} onCheckedChange={(e) => setAddPageBreak(e.checked)}>
                    <Checkbox.HiddenInput />
                    <Checkbox.Control>
                      <Checkbox.Indicator />
                    </Checkbox.Control>
                    <Checkbox.Label>Add a prayer separator ⏎ at the end of each page</Checkbox.Label>
                  </Checkbox.Root>
                </Stack>

                {isClaude ? (
                  <ClaudeModelNote />
                ) : (
                  <>
                    <Stack>
                      <Checkbox.Root checked={enhancedMultiColumn} onCheckedChange={(e) => setEnhancedMultiColumn(e.checked)}>
                        <Checkbox.HiddenInput />
                        <Checkbox.Control>
                          <Checkbox.Indicator />
                        </Checkbox.Control>
                        <Checkbox.Label>Enhanced multi column detection</Checkbox.Label>
                      </Checkbox.Root>
                    </Stack>

                    {enhancedMultiColumn && (
                      <ColumnSensitivitySlider
                        sensitivity={columnSensitivity}
                        onSensitivityChange={setColumnSensitivity}
                      />
                    )}

                    <Stack>
                      <Checkbox.Root checked={autofixErrors} onCheckedChange={(e) => setAutofixErrors(e.checked)}>
                        <Checkbox.HiddenInput />
                        <Checkbox.Control>
                          <Checkbox.Indicator />
                        </Checkbox.Control>
                        <Checkbox.Label>Automatically find and replace common mistakes</Checkbox.Label>
                      </Checkbox.Root>
                    </Stack>

                    <Stack>
                      <Checkbox.Root checked={aiCorrect} onCheckedChange={(e) => setAiCorrect(e.checked)}>
                        <Checkbox.HiddenInput />
                        <Checkbox.Control>
                          <Checkbox.Indicator />
                        </Checkbox.Control>
                        <Checkbox.Label>Correct each page with AI</Checkbox.Label>
                      </Checkbox.Root>
                      <Text fontSize="xs" color="gray.600" pl="6">
                        Always runs find and replace first. Adds roughly 30s per page; if the
                        AI is unavailable the find/replace result is kept.
                      </Text>
                    </Stack>

                    <RedSensitivityControl
                      auto={redAuto}
                      onAutoChange={setRedAuto}
                      sensitivity={redSensitivity}
                      onSensitivityChange={setRedSensitivity}
                    />
                  </>
                )}
              </Stack>
            </Dialog.Body>
            <Dialog.Footer>
              <Button variant="outline" onClick={() => setOpen(false)}>
                Cancel
              </Button>
              <Button
                colorPalette="purple"
                onClick={handleStart}
                loading={isStarting}
                disabled={willStartCount === 0}
              >
                Start All ({willStartCount})
              </Button>
            </Dialog.Footer>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );
};

export default TranscribeAllDialog;
