import { useState, useEffect, useRef } from "react";
import {
  Box,
  Button,
  Flex,
  Text,
  HStack,
  Image,
  Stack,
  Dialog,
  Portal,
  Input,
  VStack,
  Badge,
  Select,
  createListCollection,
  CloseButton,
  Progress,
  RadioGroup,
  Checkbox,
  Spinner,
} from "@chakra-ui/react";
import { LuPlus, LuTrash2 } from "react-icons/lu";
import { FaDownload, FaStop, FaFileCsv, FaCheckCircle } from "react-icons/fa";
import { MdImageNotSupported } from "react-icons/md";
import { useNavigate } from "react-router-dom";
import {
  fetchProjects,
  fetchProjectsStats,
  createProject,
  deleteProject,
  fetchUsers,
  updateProjectShares,
  startIiifDownload,
  getIiifDownloadStatus,
  cancelIiifDownload,
  startBatchTranscribe,
  getBatchTranscribeStatus,
  cancelBatchTranscribe,
  cancelBatchTranscribeAll,
  cancelIiifDownloadAll,
  clearProjectTranscriptions,
  exportTranscriptions,
  exportProjectTables,
  applyTextActions,
  startBulkAiAutofix,
  queueLayoutAnalysis,
  fetchLayoutQueue,
  getBulkAiAutofixStatus,
  cancelBulkAiAutofix,
} from "../apiUtils";
import { useAuth } from "../App";
import { toaster } from "@/components/ui/toaster";
import BatchProjectCreator from "../components/BatchProjectCreator";
import TranscribeAllDialog from "../components/TranscribeAllDialog";
import ProcessTableDialog from "../components/ProcessTableDialog";
import RedSensitivityControl from "../components/RedSensitivityControl";
import ProjectRedLevel, { describeRedLevel } from "../components/ProjectRedLevel";
import {
  DEFAULT_RED_SENSITIVITY,
  sensitivityToThreshold,
} from "../utils/redSensitivity";
import { modelLabel, isClaudeModel, DEFAULT_MODEL, AUTO_MODEL } from "../utils/modelLabels";
import ModelSelect from "../components/ModelSelect";
import ModelEvaluationDialog from "../components/ModelEvaluationDialog";
import { bestModel, formatQuality, useBestModelDefault } from "../utils/modelQuality";
import ClaudeModelNote from "../components/ClaudeModelNote";
import { useJobPacing, formatDuration } from "../utils/useJobPacing";
import { STRUCTURE_LABELS } from "../utils/tableStructures";
import { createMappingFetcher } from "../utils/convertRows";
import { planTableConversion, convertProjectTable, structureOf } from "../utils/bulkTableConversion";
import DeviceStatusBadge from "../components/DeviceStatusBadge";

const structureCollection = createListCollection({
  items: Object.entries(STRUCTURE_LABELS).map(([value, label]) => ({ label, value })),
});

const typeCollection = createListCollection({
  items: [
    { label: "Files", value: "files" },
    { label: "IIIF", value: "iiif" },
  ],
});

// ---------------------------------------------------------------------------
// Per-project IIIF download status widget
// ---------------------------------------------------------------------------
const IiifProjectStatus = ({ project, jobStatus, onDownload, onCancel }) => {
  const status = jobStatus?.status;
  const current = jobStatus?.current_page ?? 0;
  const total = jobStatus?.total_pages ?? 0;
  const pct = total > 0 ? Math.round((current / total) * 100) : 0;

  if (status === "running" || status === "pending") {
    return (
      <Stack spacing={1}>
        <Text fontSize="sm" color="blue.600">{status === "pending" ? "Starting download…" : "Downloading in background…"}</Text>
        <Progress.Root value={status === "pending" ? null : pct} maxW="260px">
          <HStack gap="3">
            <Progress.Track flex="1">
              <Progress.Range />
            </Progress.Track>
            <Progress.ValueText>{current}/{total || "?"}</Progress.ValueText>
          </HStack>
        </Progress.Root>
        <Button size="xs" variant="subtle" colorPalette="red" onClick={onCancel}>
          <FaStop /> Cancel
        </Button>
      </Stack>
    );
  }

  if (status === "waiting") {
    return (
      <Stack spacing={1}>
        <Text fontSize="sm" color="orange.500">Waiting… (same domain busy)</Text>
        <Button size="xs" variant="subtle" colorPalette="red" onClick={onCancel}>
          <FaStop /> Cancel
        </Button>
      </Stack>
    );
  }

  if (status === "failed") {
    return (
      <Stack spacing={1}>
        <Text fontSize="sm" color="red.600">Download failed: {jobStatus?.error_message}</Text>
        <Button size="xs" variant="subtle" onClick={() => onDownload(null)}>
          <FaDownload /> Retry
        </Button>
      </Stack>
    );
  }

  if (status === "cancelled" || status === "interrupted") {
    return (
      <Stack spacing={1}>
        <Text fontSize="sm" color="orange.600">
          {status === "interrupted"
            ? jobStatus?.error_message ||
              `Interrupted by a server restart at page ${current}/${total || "?"}`
            : `Cancelled at page ${current}/${total || "?"}`}
        </Text>
        <Button size="xs" variant="subtle" onClick={() => onDownload(null)}>
          <FaDownload /> Resume
        </Button>
      </Stack>
    );
  }

  // "completed" shows no separate widget - a small checkmark next to the
  // image count (rendered by the caller) is enough; a permanent "Download
  // complete" line would otherwise linger on every finished project forever.
  if (status === "completed") return null;

  // No job or status="none" – show Download button
  if (!project.iiif_url) return null;
  return (
    <Button size="sm" variant="subtle" onClick={() => onDownload(null)}>
      <FaDownload /> Download IIIF
    </Button>
  );
};


// ---------------------------------------------------------------------------
// Per-project transcription status widget
// ---------------------------------------------------------------------------
const TranscribeProjectStatus = ({ project, jobStatus, onStart, onCancel }) => {
  const [open, setOpen] = useState(false);
  const [model, setModel] = useState(DEFAULT_MODEL);
  const isClaude = isClaudeModel(model);
  const markModelTouched = useBestModelDefault(project.model_quality, setModel);
  const [mode, setMode] = useState("skip");
  const [ignoreEdges, setIgnoreEdges] = useState(true);
  const [addPageBreak, setAddPageBreak] = useState(true);
  const [autofixErrors, setAutofixErrors] = useState(true);
  const [aiCorrect, setAiCorrect] = useState(false);
  const [redSensitivity, setRedSensitivity] = useState(DEFAULT_RED_SENSITIVITY);
  const [redAuto, setRedAuto] = useState(true);
  const [rangeFrom, setRangeFrom] = useState(1);
  const [rangeTo, setRangeTo] = useState(project.image_count || 1);

  useEffect(() => {
    setRangeFrom(1);
    setRangeTo(project.image_count || 1);
  }, [project.image_count, open]);

  const status = jobStatus?.status;
  const current = jobStatus?.current_image ?? 0;
  const total = jobStatus?.total_images ?? 0;
  const pct = total > 0 ? Math.round((current / total) * 100) : 0;
  const { avgSeconds, etaSeconds } = useJobPacing(status === "running", current, total);

  // Running/pending: no dialog needed, early return is fine
  if (status === "running" || status === "pending") {
    return (
      <Stack spacing={1}>
        <Text fontSize="sm" color="purple.600">
          {status === "pending"
            ? "Starting transcription…"
            : jobStatus?.model_name === AUTO_MODEL
            ? "Choosing the best model…"
            : "Transcribing in background…"}
        </Text>
        {status === "running" && jobStatus?.model_name && jobStatus.model_name !== AUTO_MODEL && (
          <Text fontSize="xs" color="gray.600">Model: {modelLabel(jobStatus.model_name)}</Text>
        )}
        {status === "running" && <DeviceStatusBadge />}
        <Progress.Root value={status === "pending" ? null : pct} maxW="260px">
          <HStack gap="3">
            <Progress.Track flex="1">
              <Progress.Range />
            </Progress.Track>
            <Progress.ValueText>{current}/{total || "?"}</Progress.ValueText>
          </HStack>
        </Progress.Root>
        {avgSeconds != null && (
          <Text fontSize="xs" color="gray.600">
            ~{avgSeconds.toFixed(1)}s/page avg (this session)
            {etaSeconds != null && ` · ETA ${formatDuration(etaSeconds)}`}
          </Text>
        )}
        <Button size="xs" variant="subtle" colorPalette="red" onClick={onCancel}>
          <FaStop /> Cancel
        </Button>
      </Stack>
    );
  }

  // No images and no active job
  if (!status && project.image_count === 0) return null;

  // The dialog is shared by the Transcribe button (no job), Retry (failed), and
  // Resume (cancelled) buttons. It must be rendered in ALL those branches — do
  // not use early returns below so the Dialog.Root is always included.
  const dialog = (
    <Dialog.Root open={open} onOpenChange={(e) => setOpen(e.open)}>
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <Dialog.Title>Transcribe: {project.name}</Dialog.Title>
              <Dialog.CloseTrigger asChild><CloseButton size="sm" /></Dialog.CloseTrigger>
            </Dialog.Header>
            <Dialog.Body>
              <Stack spacing={4}>
                <Stack spacing={2}>
                  <Text fontWeight="bold">Model</Text>
                  <ModelSelect
                    value={model}
                    onChange={(m) => { markModelTouched(); setModel(m); }}
                    quality={project.model_quality}
                  />
                </Stack>
                <Stack spacing={2}>
                  <Text fontWeight="bold">Mode</Text>
                  <RadioGroup.Root value={mode} onValueChange={(d) => setMode(d.value)}>
                    <Stack spacing={1}>
                      <RadioGroup.Item value="skip">
                        <RadioGroup.ItemHiddenInput />
                        <RadioGroup.ItemIndicator />
                        <RadioGroup.ItemText>Skip already transcribed pages</RadioGroup.ItemText>
                      </RadioGroup.Item>
                      <RadioGroup.Item value="continue">
                        <RadioGroup.ItemHiddenInput />
                        <RadioGroup.ItemIndicator />
                        <RadioGroup.ItemText>Continue from first untranscribed page</RadioGroup.ItemText>
                      </RadioGroup.Item>
                      <RadioGroup.Item value="override">
                        <RadioGroup.ItemHiddenInput />
                        <RadioGroup.ItemIndicator />
                        <RadioGroup.ItemText>Override – re-transcribe everything</RadioGroup.ItemText>
                      </RadioGroup.Item>
                      <RadioGroup.Item value="range">
                        <RadioGroup.ItemHiddenInput />
                        <RadioGroup.ItemIndicator />
                        <RadioGroup.ItemText>Range – override selected pages only</RadioGroup.ItemText>
                      </RadioGroup.Item>
                    </Stack>
                  </RadioGroup.Root>
                  {(mode === "override" || mode === "range") && (
                    <Text fontSize="xs" color="gray.500">
                      Pages a human has manually edited keep that edit — only the
                      automatic (model) copy is refreshed. Use "Overwrite with
                      automatic" on a page to replace a manual edit on purpose.
                    </Text>
                  )}
                </Stack>
                {mode === "range" && (
                  <HStack align="end" spacing={3}>
                    <Box flex="1">
                      <Text fontWeight="bold">From</Text>
                      <Input
                        type="number"
                        min={1}
                        max={project.image_count || 1}
                        value={rangeFrom}
                        onChange={(e) => setRangeFrom(e.target.value)}
                      />
                    </Box>
                    <Box flex="1">
                      <Text fontWeight="bold">To</Text>
                      <Input
                        type="number"
                        min={1}
                        max={project.image_count || 1}
                        value={rangeTo}
                        onChange={(e) => setRangeTo(e.target.value)}
                      />
                    </Box>
                  </HStack>
                )}
                {!isClaude && (
                  <Stack>
                      <Checkbox.Root checked={ignoreEdges} onCheckedChange={(e) => setIgnoreEdges(e.checked)}>
                          <Checkbox.HiddenInput />
                          <Checkbox.Control>
                              <Checkbox.Indicator />
                          </Checkbox.Control>
                          <Checkbox.Label>Ignore lines touching edges</Checkbox.Label>
                      </Checkbox.Root>
                  </Stack>
                )}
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
              <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
              <Button colorPalette="purple" onClick={() => { setOpen(false); onStart(model, mode, ignoreEdges, rangeFrom, rangeTo, addPageBreak, sensitivityToThreshold(redSensitivity), !isClaude && autofixErrors, !isClaude && aiCorrect, !isClaude && redAuto); }}>
                Start Transcription
              </Button>
            </Dialog.Footer>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );

  if (status === "failed") {
    return (
      <>
        <Stack spacing={1}>
          <Text fontSize="sm" color="red.600">Transcription failed: {jobStatus?.error_message}</Text>
          <Button size="xs" variant="subtle" colorPalette="purple" onClick={() => setOpen(true)}>
            Retry
          </Button>
        </Stack>
        {dialog}
      </>
    );
  }

  if (status === "cancelled" || status === "interrupted") {
    return (
      <>
        <Stack spacing={1}>
          <Text fontSize="sm" color="orange.600">
            {/* The server resumes interrupted jobs by itself, so a row that is
                still "interrupted" by the time the page loads is one it chose
                not to resume; error_message says why. */}
            {status === "interrupted"
              ? jobStatus?.error_message ||
                `Interrupted by a server restart at ${current}/${total || "?"} — already transcribed pages are kept`
              : `Transcription cancelled at ${current}/${total || "?"}`}
          </Text>
          <Button size="xs" variant="subtle" colorPalette="purple" onClick={() => setOpen(true)}>
            Resume / Retry
          </Button>
        </Stack>
        {dialog}
      </>
    );
  }

  if (status === "completed") {
    return (
      <>
        <Stack spacing={1}>
          <Text fontSize="sm" color="green.600">✓ All {total || "?"} pages transcribed</Text>
          <Button size="xs" variant="subtle" colorPalette="purple" onClick={() => setOpen(true)}>
            Transcribe Again
          </Button>
        </Stack>
        {dialog}
      </>
    );
  }

  return (
    <>
      <Button size="sm" variant="subtle" colorPalette="purple" onClick={() => setOpen(true)}>
        Transcribe
      </Button>
      {dialog}
    </>
  );
};

// One line per project: the best model from the automatic model selection
// (click for details), or the progress of a comparison that is running.
const ModelQualityLine = ({ project, onOpen }) => {
  const job = project.model_eval_job;
  if (job) {
    return (
      <HStack gap={2}>
        <Spinner size="xs" color="purple.500" />
        <Text fontSize="xs" color="purple.600" cursor="pointer" onClick={onOpen}>
          {job.status === "pending" ? "Model comparison queued" : job.phase || "Comparing models"}
          {job.total ? ` (${job.done}/${job.total})` : ""}
        </Text>
      </HStack>
    );
  }
  const best = bestModel(project.model_quality);
  if (!best) return null;
  return (
    <HStack gap={1}>
      <Text fontWeight="bold" fontSize="xs">Best model:</Text>
      <Text fontSize="xs" color="gray.600" cursor="pointer" textDecoration="underline dotted" onClick={onOpen}
        title="Similarity to the reference transcription of the sample page - click for all models">
        {modelLabel(best.model)}{" "}
        <Text as="span" color="gray.500">{formatQuality(best.quality)}</Text>
      </Text>
    </HStack>
  );
};

const ProjectList = () => {
  const [projectData, setProjectData] = useState({ owned: [], shared: [] });
  const [isLoadingProjects, setIsLoadingProjects] = useState(true);
  const [statsLoaded, setStatsLoaded] = useState(false);
  const [isDialogOpen, setIsDialogOpen] = useState(false);
  const [newProject, setNewProject] = useState({
    name: "New Project",
    type: "files",
    iiif_url: "",
  });
  const [users, setUsers] = useState([]);
  const [isShareDialogOpen, setIsShareDialogOpen] = useState(false);
  const [sharingProject, setSharingProject] = useState(null);
  const [selectedUsers, setSelectedUsers] = useState([]);
  // Server-side IIIF download state
  const [iiifJobStatuses, setIiifJobStatuses] = useState({});
  const [conflictDialog, setConflictDialog] = useState({ open: false, projectId: null, imageCount: 0 });
  // Server-side transcription state
  const [transcribeJobStatuses, setTranscribeJobStatuses] = useState({});
  const [isStoppingAll, setIsStoppingAll] = useState(false);
  const [isExportDialogOpen, setIsExportDialogOpen] = useState(false);
  const [selectedIds, setSelectedIds] = useState([]);
  const [isDeletingSelected, setIsDeletingSelected] = useState(false);
  const [isClearingSelected, setIsClearingSelected] = useState(false);
  const [textActionsOpen, setTextActionsOpen] = useState(false);
  const [textActions, setTextActions] = useState({ add: false, remove: false, strip: false });
  const [isApplyingTextActions, setIsApplyingTextActions] = useState(false);
  const [convertTarget, setConvertTarget] = useState("content");
  const [convertProgress, setConvertProgress] = useState(null); // { done, total } while running
  const [aiJob, setAiJob] = useState(null);
  // Layout analysis queue (whole manuscripts, no AI)
  const [layoutJobs, setLayoutJobs] = useState([]);
  const [layoutForce, setLayoutForce] = useState(false);
  const [isQueueingLayout, setIsQueueingLayout] = useState(false);
  const pollingRef = useRef(null);
  const transcribePollingRef = useRef(null);
  // Automatic model selection dialog: the projects it works on (null = closed)
  const [modelEvalProjects, setModelEvalProjects] = useState(null);
  const navigate = useNavigate();
  const { currentUser, logout } = useAuth();

  // Re-read the projects list and re-seed the job statuses from it. Used
  // wherever something finished that changes what the cards show (row counts,
  // job states) without a page reload.
  // Two phases: the list itself (names, thumbnails, jobs) comes back at once;
  // the per-project counts are the slow part, so they are fetched afterwards
  // and merged in while the cards are already on screen.
  const refreshProjects = async () => {
    const data = await fetchProjects(false);
    setProjectData(data);
    const statuses = {};
    const txStatuses = {};
    [...(data.owned || []), ...(data.shared || [])].forEach((p) => {
      if (p.iiif_download_job) statuses[p.id] = p.iiif_download_job;
      if (p.batch_transcribe_job) txStatuses[p.id] = p.batch_transcribe_job;
    });
    setIiifJobStatuses(statuses);
    setTranscribeJobStatuses(txStatuses);
    setStatsLoaded(false);
    fetchProjectsStats()
      .then((stats) => {
        const merge = (list) => list.map((p) => ({ ...p, ...(stats[p.id] || {}) }));
        setProjectData((prev) => ({ owned: merge(prev.owned), shared: merge(prev.shared) }));
        setStatsLoaded(true);
      })
      .catch((error) => console.error("Failed to load project statistics:", error));
    return data;
  };

  useEffect(() => {
    setIsLoadingProjects(true);
    refreshProjects()
      .catch((error) => {
        // fetchProjects already reported the error to the user
        console.error("Failed to load projects:", error);
      })
      .finally(() => setIsLoadingProjects(false));
    if (currentUser) {
      fetchUsers().then(setUsers);
    }
  }, [currentUser]);

  // Drop selected ids that no longer exist (e.g. deleted from another tab).
  useEffect(() => {
    const ownedIds = new Set(projectData.owned.map((p) => p.id));
    setSelectedIds((prev) => {
      const next = prev.filter((id) => ownedIds.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [projectData.owned]);

  // Poll running jobs every 3s
  useEffect(() => {
    const runningIds = Object.entries(iiifJobStatuses)
      .filter(([, s]) => s?.status === "running" || s?.status === "pending" || s?.status === "waiting")
      .map(([id]) => parseInt(id));

    if (runningIds.length === 0) {
      clearInterval(pollingRef.current);
      pollingRef.current = null;
      return;
    }
    if (pollingRef.current) return; // already polling

    pollingRef.current = setInterval(async () => {
      const updates = {};
      await Promise.all(
        runningIds.map(async (projectId) => {
          try {
            const status = await getIiifDownloadStatus(projectId);
            updates[projectId] = status;
          } catch { /* leave this project's status unchanged */ }
        })
      );
      setIiifJobStatuses((prev) => ({ ...prev, ...updates }));
      // Refresh project list when any job completes
      const anyDone = Object.values(updates).some(
        (s) => s?.status === "completed" || s?.status === "failed" || s?.status === "cancelled"
      );
      if (anyDone) {
        fetchProjects().then((data) => {
          setProjectData(data);
          const statuses = {};
          const txStatuses = {};
          [...(data.owned || []), ...(data.shared || [])].forEach((p) => {
            if (p.iiif_download_job) statuses[p.id] = p.iiif_download_job;
            if (p.batch_transcribe_job) txStatuses[p.id] = p.batch_transcribe_job;
          });
          setIiifJobStatuses((prev) => ({ ...prev, ...statuses }));
          setTranscribeJobStatuses((prev) => ({ ...prev, ...txStatuses }));
        });
      }
    }, 3000);

    return () => {
      clearInterval(pollingRef.current);
      pollingRef.current = null;
    };
  }, [iiifJobStatuses]);

  // Poll running transcription jobs every 3s
  useEffect(() => {
    const runningIds = Object.entries(transcribeJobStatuses)
      .filter(([, s]) => s?.status === "running" || s?.status === "pending")
      .map(([id]) => parseInt(id));

    if (runningIds.length === 0) {
      clearInterval(transcribePollingRef.current);
      transcribePollingRef.current = null;
      return;
    }
    if (transcribePollingRef.current) return;

    transcribePollingRef.current = setInterval(async () => {
      const updates = {};
      await Promise.all(
        runningIds.map(async (projectId) => {
          try {
            const status = await getBatchTranscribeStatus(projectId);
            updates[projectId] = status;
          } catch { /* leave this project's status unchanged */ }
        })
      );
      setTranscribeJobStatuses((prev) => ({ ...prev, ...updates }));
      const anyDone = Object.values(updates).some(
        (s) => s?.status === "completed" || s?.status === "failed" || s?.status === "cancelled"
      );
      if (anyDone) {
        fetchProjects().then((data) => {
          setProjectData(data);
          const txStatuses = {};
          [...(data.owned || []), ...(data.shared || [])].forEach((p) => {
            if (p.batch_transcribe_job) txStatuses[p.id] = p.batch_transcribe_job;
          });
          setTranscribeJobStatuses((prev) => ({ ...prev, ...txStatuses }));
        });
      }
    }, 3000);

    return () => {
      clearInterval(transcribePollingRef.current);
      transcribePollingRef.current = null;
    };
  }, [transcribeJobStatuses]);

  // While model comparisons run, re-read the (fast, count-free) project list
  // every 5s and take over only the comparison fields, so the counts loaded
  // by refreshProjects stay.
  const evalRunning = [...projectData.owned, ...projectData.shared].some((p) => p.model_eval_job);
  useEffect(() => {
    if (!evalRunning) return undefined;
    const t = setInterval(async () => {
      try {
        const data = await fetchProjects(false);
        const byId = {};
        [...(data.owned || []), ...(data.shared || [])].forEach((p) => { byId[p.id] = p; });
        const merge = (list) => list.map((p) => byId[p.id]
          ? { ...p, model_quality: byId[p.id].model_quality, model_eval: byId[p.id].model_eval, model_eval_job: byId[p.id].model_eval_job }
          : p);
        setProjectData((prev) => ({ owned: merge(prev.owned), shared: merge(prev.shared) }));
      } catch { /* try again next tick */ }
    }, 5000);
    return () => clearInterval(t);
  }, [evalRunning]);

  const handleStartTranscribe = async (projectId, model, mode, ignoreEdges, rangeFrom, rangeTo, addPageBreak, redThreshold = sensitivityToThreshold(DEFAULT_RED_SENSITIVITY), autofixErrors = true, aiCorrect = false, redAuto = false) => {
    const parsedRangeFrom = Number(rangeFrom);
    const parsedRangeTo = Number(rangeTo);
    const project = [...projectData.owned, ...projectData.shared].find((entry) => entry.id === projectId);
    if (mode === "range") {
      const maxPages = project?.image_count || 0;
      if (!Number.isInteger(parsedRangeFrom) || !Number.isInteger(parsedRangeTo) || parsedRangeFrom < 1 || parsedRangeTo < parsedRangeFrom || parsedRangeTo > maxPages) {
        toaster.create({
          title: "Invalid range",
          description: `Choose a valid page range between 1 and ${maxPages}.`,
          type: "error",
          duration: 5000,
        });
        return;
      }
    }

    try {
      await startBatchTranscribe(
        projectId,
        model,
        mode,
        ignoreEdges,
        mode === "range" ? parsedRangeFrom : null,
        mode === "range" ? parsedRangeTo : null,
        addPageBreak,
        redThreshold,
        // This dialog has no multi-column controls; undefined lets the API
        // defaults apply rather than duplicating them here.
        undefined,
        undefined,
        autofixErrors,
        aiCorrect,
        redAuto
      );
      setTranscribeJobStatuses((prev) => ({
        ...prev,
        [projectId]: {
          status: "pending",
          current_image: 0,
          total_images: mode === "range" ? parsedRangeTo - parsedRangeFrom + 1 : 0,
        },
      }));
      toaster.create({
        title: "Transcription started",
        description: "Runs in background — you can close the browser.",
        type: "success",
        duration: 3000,
      });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleCancelTranscribe = async (projectId) => {
    try {
      await cancelBatchTranscribe(projectId);
      setTranscribeJobStatuses((prev) => ({
        ...prev,
        [projectId]: { ...prev[projectId], status: "cancelled" },
      }));
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  // Two different things can be exported as CSV, so the button asks first.
  const handleExportCSV = async (what) => {
    setIsExportDialogOpen(false);
    try {
      if (what === "tables") {
        await exportProjectTables();
      } else {
        await exportTranscriptions();
      }
    } catch (e) {
      toaster.create({ title: "Export failed", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleDownloadAll = async () => {
    const pool = selectedIds.length > 0 ? selectedProjects : projectData.owned;
    const toDownload = pool.filter(
      (p) => p.type === "iiif" && p.iiif_url &&
        !["running", "pending", "waiting", "completed"].includes(iiifJobStatuses[p.id]?.status)
    );
    if (toDownload.length === 0) {
      toaster.create({ title: "Nothing to download", type: "info", duration: 3000 });
      return;
    }
    toaster.create({
      title: `Starting ${toDownload.length} download(s)`,
      type: "success",
      duration: 3000,
    });
    // Sequential on purpose: the server queues downloads per domain anyway, and
    // firing every POST at once contended on SQLite hard enough that starts
    // could silently fail.
    for (const p of toDownload) {
      await handleServerIiifDownload(p.id, null);
    }
  };

  // Anything the user could still stop – drives the Stop All button's
  // visibility and its confirmation text.
  const activeDownloadCount = Object.values(iiifJobStatuses).filter((s) =>
    ["running", "pending", "waiting"].includes(s?.status)
  ).length;
  const activeTranscribeCount = Object.values(transcribeJobStatuses).filter((s) =>
    ["running", "pending"].includes(s?.status)
  ).length;
  const activeJobCount = activeDownloadCount + activeTranscribeCount;

  const handleStopAll = async () => {
    const parts = [];
    if (activeTranscribeCount) parts.push(`${activeTranscribeCount} transcription job(s)`);
    if (activeDownloadCount) parts.push(`${activeDownloadCount} download job(s)`);
    if (!window.confirm(`Stop ${parts.join(" and ")}?\n\nWork already finished is kept — each project can be resumed later.`)) {
      return;
    }
    setIsStoppingAll(true);
    try {
      const [tx, dl] = await Promise.all([
        cancelBatchTranscribeAll(),
        cancelIiifDownloadAll(),
      ]);
      toaster.create({
        title: "Stopping all jobs",
        description: `Cancelled ${tx.count} transcription job(s) and ${dl.count} download job(s). A page already being processed finishes first.`,
        type: "success",
        duration: 6000,
      });
      const data = await fetchProjects();
      setProjectData(data);
      const statuses = {};
      const txStatuses = {};
      [...(data.owned || []), ...(data.shared || [])].forEach((p) => {
        if (p.iiif_download_job) statuses[p.id] = p.iiif_download_job;
        if (p.batch_transcribe_job) txStatuses[p.id] = p.batch_transcribe_job;
      });
      setIiifJobStatuses(statuses);
      setTranscribeJobStatuses(txStatuses);
    } catch (e) {
      toaster.create({ title: "Stop All failed", description: e.message, type: "error", duration: 6000 });
    } finally {
      setIsStoppingAll(false);
    }
  };

  const handleTranscribeAllJobsStarted = (projectIds) => {
    const updates = {};
    projectIds.forEach((id) => {
      updates[id] = { status: "pending", current_image: 0, total_images: 0 };
    });
    setTranscribeJobStatuses((prev) => ({ ...prev, ...updates }));
  };

  const handleServerIiifDownload = async (projectId, confirm = null) => {
    try {
      const { status, data } = await startIiifDownload(projectId, confirm);
      if (status === 409 && data.conflict) {
        setConflictDialog({ open: true, projectId, imageCount: data.image_count });
        return;
      }
      if (status === 409 && !data.conflict) {
        toaster.create({ title: "Already running", description: data.error, type: "warning", duration: 3000 });
        return;
      }
      // Mark as running immediately
      setIiifJobStatuses((prev) => ({
        ...prev,
        [projectId]: { status: "running", current_page: 0, total_pages: 0 },
      }));
      toaster.create({ title: "Download started", description: `Starting from page ${data.start_page}`, type: "success", duration: 3000 });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleCancelIiifDownload = async (projectId) => {
    try {
      await cancelIiifDownload(projectId);
      setIiifJobStatuses((prev) => ({ ...prev, [projectId]: { ...prev[projectId], status: "cancelled" } }));
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleCreateProject = async () => {
    const data = await createProject(newProject);
    if (data) {
      setProjectData(prev => ({
        ...prev,
        owned: [...prev.owned, { id: data.id, ...newProject, first_thumbnail: null, owner_id: currentUser.id, is_owner: true, image_count: 0, transcribed_count: 0, content_count: 0 }]
      }));
      setIsDialogOpen(false);
      if (newProject.type === "iiif" && newProject.iiif_url) {
        // Start server-side download immediately; navigate to project page
        await handleServerIiifDownload(data.id);
        navigate(`/project/${data.id}`);
      } else {
        navigate(`/project/${data.id}`);
      }
    }
  };

  const handleDeleteProject = async (id) => {
    if (window.confirm("Are you sure you want to delete this project? This will permanently delete all images and data.")) {
      await deleteProject(id);
      setSelectedIds((prev) => prev.filter((sid) => sid !== id));
      await refreshProjects();
    }
  };

  const toggleSelectProject = (id) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((sid) => sid !== id) : [...prev, id]
    );
  };

  const toggleSelectAll = () => {
    const ownedIds = projectData.owned.map((p) => p.id);
    const allSelected = ownedIds.length > 0 && ownedIds.every((id) => selectedIds.includes(id));
    setSelectedIds(allSelected ? [] : ownedIds);
  };

  const selectByFilter = (predicate) => {
    setSelectedIds(projectData.owned.filter(predicate).map((p) => p.id));
  };

  const invertSelection = () => {
    setSelectedIds((prev) =>
      projectData.owned.filter((p) => !prev.includes(p.id)).map((p) => p.id)
    );
  };

  const quickSelectFilters = [
    { label: "transcribed", predicate: (p) => p.transcribed_count > 0 },
    { label: "not transcribed", predicate: (p) => !p.transcribed_count },
    { label: "filled table", predicate: (p) => p.content_count > 0 },
    { label: "empty table", predicate: (p) => !p.content_count },
    { label: "with images", predicate: (p) => p.image_count > 0 },
    { label: "without images", predicate: (p) => !p.image_count },
  ];

  const selectedProjects = projectData.owned.filter((p) => selectedIds.includes(p.id));

  const handleDeleteSelected = async () => {
    if (selectedProjects.length === 0) return;
    if (
      !window.confirm(
        `Delete ${selectedProjects.length} selected project(s)? This will permanently delete all images and data.`
      )
    ) {
      return;
    }
    setIsDeletingSelected(true);
    try {
      const idsToDelete = selectedProjects.map((p) => p.id);
      await Promise.all(idsToDelete.map((id) => deleteProject(id)));
      setSelectedIds([]);
      await refreshProjects();
      toaster.create({
        title: "Projects deleted",
        description: `Deleted ${idsToDelete.length} project(s).`,
        type: "success",
        duration: 3000,
      });
    } catch (e) {
      toaster.create({ title: "Delete failed", description: e.message, type: "error", duration: 5000 });
    } finally {
      setIsDeletingSelected(false);
    }
  };

  // Clears only the main (human/manual) transcription; the model's own
  // output (auto_transcribed_text) is kept, so nothing OCR produced is lost.
  const handleClearTranscriptions = async (project) => {
    if (!project.transcribed_count) return;
    if (
      !window.confirm(
        `Clear the manual transcription of all ${project.transcribed_count} transcribed page(s) in "${project.name}"?\n\n` +
        "This cannot be undone. The automatic (model) transcription is kept and can still be reviewed or reapplied per page."
      )
    ) {
      return;
    }
    try {
      const result = await clearProjectTranscriptions(project.id);
      toaster.create({
        title: "Transcription cleared",
        description: `Cleared ${result.cleared_count} page(s) in "${project.name}".`,
        type: "success",
        duration: 4000,
      });
      await refreshProjects();
    } catch (error) {
      toaster.create({
        title: "Error",
        description: error.message || "Failed to clear transcriptions",
        type: "error",
        duration: 5000,
      });
    }
  };

  // Bulk version of handleClearTranscriptions: clears every selected project
  // (or every owned project when nothing is selected) that actually has a
  // manual transcription to clear.
  const handleConvertTables = async () => {
    const plan = planTableConversion(selectedProjects, convertTarget);
    if (plan.convert.length === 0) return;
    const label = STRUCTURE_LABELS[convertTarget];
    if (
      !window.confirm(
        `Convert the table of ${plan.convert.length} project(s) to ${label}?\n\n` +
        "The saved table is replaced. Columns without a counterpart in the new structure are dropped, " +
        "and the conversion cannot be undone."
      )
    ) {
      return;
    }
    const fetchMapping = createMappingFetcher();
    const failed = [];
    setConvertProgress({ done: 0, total: plan.convert.length });
    for (const project of plan.convert) {
      try {
        await convertProjectTable(project, convertTarget, fetchMapping);
      } catch (e) {
        console.error(`Table conversion failed for project ${project.id}:`, e);
        failed.push(`${project.name}: ${e.message}`);
      }
      setConvertProgress((prev) => ({ ...prev, done: prev.done + 1 }));
    }
    setConvertProgress(null);
    await refreshProjects();
    toaster.create({
      title: failed.length ? "Some tables failed" : "Tables converted",
      description: failed.length
        ? `Converted ${plan.convert.length - failed.length} of ${plan.convert.length}. ${failed[0]}`
        : `${plan.convert.length} table(s) converted to ${label}.`,
      type: failed.length ? "warning" : "success",
      duration: 6000,
    });
  };

  const handleClearTranscriptionsBulk = async () => {
    const pool = selectedIds.length > 0 ? selectedProjects : projectData.owned;
    const targets = pool.filter((p) => p.transcribed_count > 0);
    if (targets.length === 0) {
      toaster.create({ title: "Nothing to clear", type: "info", duration: 3000 });
      return;
    }
    if (
      !window.confirm(
        `Clear the manual transcription of ${targets.length} project(s)?\n\n` +
        "This cannot be undone. The automatic (model) transcription is kept for each project and can still be reviewed or reapplied per page."
      )
    ) {
      return;
    }
    setIsClearingSelected(true);
    try {
      const results = await Promise.allSettled(
        targets.map((p) => clearProjectTranscriptions(p.id))
      );
      const failed = results.filter((r) => r.status === "rejected");
      await refreshProjects();
      if (failed.length > 0) {
        toaster.create({
          title: "Some projects failed",
          description: `Cleared ${targets.length - failed.length} of ${targets.length} project(s). ${failed[0].reason?.message || ""}`,
          type: "warning",
          duration: 6000,
        });
      } else {
        toaster.create({
          title: "Transcriptions cleared",
          description: `Cleared ${targets.length} project(s).`,
          type: "success",
          duration: 4000,
        });
      }
    } finally {
      setIsClearingSelected(false);
    }
  };

  // Repairs pages transcribed earlier with the wrong settings. Needs an
  // explicit selection: unlike the other bulk buttons there is no "All".
  const handleApplyTextActions = async () => {
    if (
      !window.confirm(
        `Apply the chosen changes to the transcriptions of ${selectedProjects.length} project(s)?\n\n` +
        "This rewrites the saved text of every transcribed page and cannot be undone."
      )
    ) {
      return;
    }
    setIsApplyingTextActions(true);
    try {
      const result = await applyTextActions({
        projectIds: selectedProjects.map((p) => p.id),
        addPageBreak: textActions.add,
        removePageBreak: textActions.remove,
        stripMarkup: textActions.strip,
      });
      setTextActionsOpen(false);
      await refreshProjects();
      toaster.create({
        title: "Text actions applied",
        description:
          `Updated ${result.updated_pages} page(s) in ${result.projects.length} project(s).` +
          (result.skipped.length ? ` Skipped ${result.skipped.length} (e.g. transcription in progress).` : ""),
        type: result.skipped.length ? "warning" : "success",
        duration: 6000,
      });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    } finally {
      setIsApplyingTextActions(false);
    }
  };

  // Follow the bulk AI autofix while it runs, and pick it up again when the
  // Advanced dialog is reopened after a page reload.
  useEffect(() => {
    if (!textActionsOpen && !aiJob?.running) return;
    let timer;
    const tick = async () => {
      try {
        const status = await getBulkAiAutofixStatus();
        setAiJob((prev) => {
          if (prev?.running && !status.running && status.status === "completed") {
            toaster.create({
              title: "AI autofix finished",
              description: `Changed ${status.changed} of ${status.total} page(s).`,
              type: "success",
              duration: 6000,
            });
            refreshProjects();
          }
          return status;
        });
        if (status.running) timer = setTimeout(tick, 3000);
      } catch { /* stop polling on error */ }
    };
    tick();
    return () => clearTimeout(timer);
  }, [textActionsOpen, aiJob?.running]);

  // Follow the layout queue while the Advanced dialog is open.
  const layoutActive = layoutJobs.some((j) => j.status === "pending" || j.status === "running");
  useEffect(() => {
    if (!textActionsOpen) return;
    let timer;
    const tick = async () => {
      try {
        const q = await fetchLayoutQueue();
        setLayoutJobs(q.jobs || []);
        if ((q.jobs || []).some((j) => j.status === "pending" || j.status === "running")) timer = setTimeout(tick, 3000);
      } catch { /* stop polling on error */ }
    };
    tick();
    return () => clearTimeout(timer);
  }, [textActionsOpen, layoutActive]);

  const handleQueueLayout = async () => {
    if (selectedIds.length === 0) return;
    setIsQueueingLayout(true);
    try {
      const res = await queueLayoutAnalysis(selectedIds, layoutForce);
      setLayoutJobs(res.jobs || []);
      toaster.create({
        title: "Layout analysis queued",
        description:
          `${res.queued.length} manuscript(s) queued` +
          (res.already_queued.length ? `, ${res.already_queued.length} already in the queue` : "") + ".",
        type: "success",
        duration: 4000,
      });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    } finally {
      setIsQueueingLayout(false);
    }
  };

  const handleStartAiAutofix = async () => {
    const what = selectedIds.length > 0 ? `${selectedIds.length} selected project(s)` : "ALL your projects";
    if (
      !window.confirm(
        `Send the transcribed text of ${what} through find/replace and AI autofix?\n\n` +
        "This takes roughly 30 s per page, runs in the background, and rewrites the saved text of every changed page. It cannot be undone."
      )
    ) {
      return;
    }
    try {
      setAiJob(await startBulkAiAutofix(selectedIds));
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const textActionCheckbox = (key, label, exclusiveWith) => (
    <Checkbox.Root
      checked={textActions[key]}
      onCheckedChange={(e) =>
        setTextActions((prev) => ({
          ...prev,
          [key]: !!e.checked,
          ...(e.checked && exclusiveWith ? { [exclusiveWith]: false } : {}),
        }))
      }
    >
      <Checkbox.HiddenInput />
      <Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>
      <Checkbox.Label>{label}</Checkbox.Label>
    </Checkbox.Root>
  );

  const handleShareProject = async (project) => {
    setSharingProject(project);
    setSelectedUsers(project.shared_users || []);
    setIsShareDialogOpen(true);
  };

  const handleConfirmShare = async () => {
    if (!sharingProject) return;

    try {
      await updateProjectShares(sharingProject.id, selectedUsers);
      setIsShareDialogOpen(false);
      setSharingProject(null);
      setSelectedUsers([]);
      // Refresh projects to show updated sharing status
      fetchProjects().then(setProjectData);
    } catch (error) {
      console.error("Failed to update project shares:", error);
    }
  };

  return (
    <Box p={4}>
      <Flex justify="space-between" align="center" mb={4}>
        <Image src="/logo.svg" alt="Ritus Logo" height="40px" />
        <HStack>
          <Text fontSize="sm" color="gray.500">v.1.23</Text>
          {currentUser && (
            <>
              <Text fontSize="sm">Welcome, {currentUser.username}</Text>
              <Button onClick={() => navigate('/users')} variant="ghost" size="sm">
                Settings
              </Button>
              <Button onClick={logout} variant="ghost" size="sm" colorScheme="red">
                Logout
              </Button>
            </>
          )}
        </HStack>
      </Flex>
      <HStack mb={4} spacing={3}>
        <Text fontSize="2xl" fontWeight="bold">
          Projects
        </Text>
        <Dialog.Root
          open={isDialogOpen}
          onOpenChange={(e) => setIsDialogOpen(e.open)}
        >
          <Dialog.Trigger asChild>
            <Button variant="solid">
              <LuPlus />
              New Project
            </Button>
          </Dialog.Trigger>
          <Portal>
            <Dialog.Backdrop />
            <Dialog.Positioner>
              <Dialog.Content>
                <Dialog.Header>
                  <Dialog.Title>Create New Project</Dialog.Title>
                </Dialog.Header>
                <Dialog.Body>
                  <Stack spacing={4}>
                    <Box>
                      <Text fontWeight="bold" mb={2}>
                        Name
                      </Text>
                      <Input
                        defaultValue={newProject.name}
                        onChange={(e) =>
                          setNewProject({ ...newProject, name: e.target.value })
                        }
                        variant="outline"
                        placeholder="Enter project name"
                      />
                    </Box>
                    <Box>
                      <Text fontWeight="bold" mb={2}>
                        Type
                      </Text>
                      <Select.Root
                        collection={typeCollection}
                        value={[newProject.type]}
                        onValueChange={(details) =>
                          setNewProject({ ...newProject, type: details.value[0] })
                        }
                      >
                        <Select.HiddenSelect />
                        <Select.Control>
                          <Select.Trigger>
                            <Select.ValueText placeholder="Select type" />
                          </Select.Trigger>
                          <Select.IndicatorGroup>
                            <Select.Indicator />
                          </Select.IndicatorGroup>
                        </Select.Control>
                        <Select.Positioner>
                          <Select.Content>
                            {typeCollection.items.map((item) => (
                              <Select.Item item={item} key={item.value}>
                                {item.label}
                                <Select.ItemIndicator />
                              </Select.Item>
                            ))}
                          </Select.Content>
                        </Select.Positioner>
                      </Select.Root>
                    </Box>
                    {newProject.type === "iiif" && (
                      <Box>
                        <Text fontWeight="bold" mb={2}>
                          IIIF URL
                        </Text>
                        <Input
                          defaultValue={newProject.iiif_url}
                          onChange={(e) =>
                            setNewProject({
                              ...newProject,
                              iiif_url: e.target.value,
                            })
                          }
                          variant="outline"
                          placeholder="Enter IIIF URL here"
                        />
                      </Box>
                    )}
                  </Stack>
                </Dialog.Body>
                <Dialog.Footer>
                  <Dialog.ActionTrigger asChild>
                    <Button
                      variant="outline"
                      onClick={() => setIsDialogOpen(false)}
                    >
                      Cancel
                    </Button>
                  </Dialog.ActionTrigger>
                  <Button onClick={handleCreateProject}>Create</Button>
                </Dialog.Footer>
              </Dialog.Content>
            </Dialog.Positioner>
          </Portal>
        </Dialog.Root>
        <BatchProjectCreator 
          onProjectsCreated={() => refreshProjects()}
        />
        <Button variant="outline" size="sm" onClick={handleDownloadAll}>
          <FaDownload /> {selectedIds.length > 0 ? `Download Selected (${selectedIds.length})` : "Download All"}
        </Button>
        {modelEvalProjects && (
          <ModelEvaluationDialog
            open
            onClose={() => setModelEvalProjects(null)}
            projects={modelEvalProjects}
            onChanged={refreshProjects}
          />
        )}
        <TranscribeAllDialog
          projects={selectedIds.length > 0 ? selectedProjects : projectData.owned}
          onJobsStarted={handleTranscribeAllJobsStarted}
          triggerLabel={selectedIds.length > 0 ? `Transcribe Selected (${selectedIds.length})` : "Transcribe All"}
          dialogTitle={selectedIds.length > 0 ? "Transcribe Selected Projects" : "Transcribe All Projects"}
        />
        <Button
          variant="outline"
          size="sm"
          onClick={() => setModelEvalProjects(
            (selectedIds.length > 0 ? selectedProjects : projectData.owned).filter((p) => p.image_count > 0)
          )}
          title="Rate every model's quality on each manuscript (sample page vs. a Claude reference) so the best model is chosen by default"
        >
          {selectedIds.length > 0 ? `Auto model selection (${selectedIds.length})` : "Auto model selection"}
        </Button>
        {selectedIds.length > 0 && (
          <Button
            variant="outline"
            colorPalette="red"
            size="sm"
            onClick={handleDeleteSelected}
            loading={isDeletingSelected}
          >
            <LuTrash2 /> Delete Selected ({selectedIds.length})
          </Button>
        )}
        {selectedIds.length > 0 && (
          <Button variant="ghost" size="sm" onClick={() => setSelectedIds([])}>
            Clear selection
          </Button>
        )}
        <ProcessTableDialog
          ownedProjects={projectData.owned}
          sharedProjects={projectData.shared}
          onFinished={refreshProjects}
        />
        <Button variant="outline" size="sm" onClick={() => setIsExportDialogOpen(true)}>
          <FaFileCsv /> Export CSV
        </Button>
        {activeJobCount > 0 && (
          <Button
            variant="solid"
            colorPalette="red"
            size="sm"
            onClick={handleStopAll}
            loading={isStoppingAll}
          >
            <FaStop /> Stop All ({activeJobCount})
          </Button>
        )}
        <Button variant="outline" size="sm" onClick={() => setTextActionsOpen(true)}>
          Advanced…
        </Button>
      </HStack>
      
      {/* Owned Projects Section */}
      {projectData.owned.length > 0 && (
        <Box>
          <HStack mb={4} spacing={3}>
            <Checkbox.Root
              checked={
                projectData.owned.every((p) => selectedIds.includes(p.id))
                  ? true
                  : selectedIds.length > 0
                  ? "indeterminate"
                  : false
              }
              onCheckedChange={toggleSelectAll}
            >
              <Checkbox.HiddenInput />
              <Checkbox.Control>
                <Checkbox.Indicator />
              </Checkbox.Control>
            </Checkbox.Root>
            <Text fontSize="xl" fontWeight="bold">My Projects</Text>
            {selectedIds.length > 0 && (
              <Text fontSize="sm" color="gray.600">{selectedIds.length} selected</Text>
            )}
          </HStack>
          <HStack mb={4} mt={-3} spacing={1} fontSize="xs" color="gray.500" wrap="wrap">
            <Text as="span">select all:</Text>
            {quickSelectFilters.map((f, i) => (
              <Text as="span" key={f.label}>
                {i > 0 && "· "}
                <Text
                  as="span"
                  cursor="pointer"
                  textDecoration="underline"
                  _hover={{ color: "purple.600" }}
                  onClick={() => selectByFilter(f.predicate)}
                >
                  {f.label}
                </Text>
              </Text>
            ))}
            <Text as="span">·</Text>
            <Text
              as="span"
              cursor="pointer"
              textDecoration="underline"
              _hover={{ color: "purple.600" }}
              onClick={invertSelection}
            >
              invert selection
            </Text>
          </HStack>
          <Stack spacing={4}>
            {projectData.owned.map((project) => (
              <Flex
                key={project.id}
                p={4}
                borderWidth="1px"
                borderRadius="lg"
                bg={selectedIds.includes(project.id) ? "purple.50" : "white"}
                boxShadow="sm"
              >
                <HStack spacing={4} w="full">
                  <Checkbox.Root
                    checked={selectedIds.includes(project.id)}
                    onCheckedChange={() => toggleSelectProject(project.id)}
                    alignSelf="flex-start"
                    mt={2}
                  >
                    <Checkbox.HiddenInput />
                    <Checkbox.Control>
                      <Checkbox.Indicator />
                    </Checkbox.Control>
                  </Checkbox.Root>
                  <Image
                    src={project.first_thumbnail}
                    fallback={
                      <MdImageNotSupported
                        size={100}
                        color="gray.500"
                        bg="gray.100"
                        p={2}
                      />
                    }
                    boxSize="100px"
                    objectFit="cover"
                    borderRadius="md"
                    onClick={() => navigate(`/project/${project.id}`)}
                    cursor="pointer"
                  />
                  <Stack flex={1} spacing={2}>
                    <HStack>
                      <Text fontWeight="bold">Name:</Text>
                      <Text
                        cursor="pointer"
                        onClick={() => navigate(`/project/${project.id}`)}
                        _hover={{ textDecoration: "underline" }}
                      >
                        {project.name}
                      </Text>
                    </HStack>
                    <HStack>
                      <Text fontWeight="bold">Type:</Text>
                      <Text>{project.type}</Text>
                    </HStack>
                    {project.iiif_url && (
                      <HStack>
                        <Text fontWeight="bold" fontSize="xs">IIIF URL:</Text>
                        <Text fontSize="sm" color="gray.500" maxW="400px" isTruncated>{project.iiif_url}</Text>
                      </HStack>
                    )}
                    <HStack>
                      {project.image_count > 0 && (
                        <>
                          <Text fontSize="sm" color="gray.600">{project.image_count} images</Text>
                          {iiifJobStatuses[project.id]?.status === "completed" && (
                            <FaCheckCircle color="var(--chakra-colors-green-600)" title="Download complete" />
                          )}
                          {project.transcribed_count > 0 && (
                            <Text fontSize="sm" color="green.600">· {project.transcribed_count} transcribed</Text>
                          )}
                        </>
                      )}
                      <Text
                        fontSize="sm"
                        color={project.content_count > 0 ? "blue.600" : "gray.500"}
                      >
                        {project.image_count > 0 ? "· " : ""}
                        {statsLoaded ? `${project.content_count ?? 0} rows in table` : "loading details…"}
                      </Text>
                    </HStack>
                    {project.transcription_models?.length > 0 && (
                      <HStack>
                        <Text fontWeight="bold" fontSize="xs">
                          {project.transcription_models.length > 1 ? "Models:" : "Model:"}
                        </Text>
                        <Text fontSize="xs" color="gray.600">
                          {project.transcription_models.map(modelLabel).join(", ")}
                        </Text>
                      </HStack>
                    )}
                    <ModelQualityLine project={project} onOpen={() => setModelEvalProjects([project])} />
                    <ProjectRedLevel project={project} onChanged={refreshProjects} />
                  </Stack>
                  <HStack alignItems="flex-start">
                    {project.type === "iiif" && (
                      <IiifProjectStatus
                        project={project}
                        jobStatus={iiifJobStatuses[project.id]}
                        onDownload={(confirm) => handleServerIiifDownload(project.id, confirm)}
                        onCancel={() => handleCancelIiifDownload(project.id)}
                      />
                    )}
                    <TranscribeProjectStatus
                      project={project}
                      jobStatus={transcribeJobStatuses[project.id]}
                      onStart={(model, mode, ignoreEdges, rangeFrom, rangeTo, addPageBreak, redThreshold, autofixErrors, aiCorrect, redAuto) => handleStartTranscribe(project.id, model, mode, ignoreEdges, rangeFrom, rangeTo, addPageBreak, redThreshold, autofixErrors, aiCorrect, redAuto)}
                      onCancel={() => handleCancelTranscribe(project.id)}
                    />
                    <ProcessTableDialog
                      project={project}
                      onFinished={refreshProjects}
                    />
                    <Button
                      onClick={() => handleShareProject(project)}
                      variant="subtle"
                      size="sm"
                    >
                      Share
                    </Button>
                    {project.transcribed_count > 0 && (
                      <Button
                        onClick={() => handleClearTranscriptions(project)}
                        variant="subtle"
                        colorPalette="orange"
                        size="sm"
                      >
                        Clear transcription
                      </Button>
                    )}
                    <Button
                      onClick={() => handleDeleteProject(project.id)}
                      variant="subtle"
                      colorScheme="red"
                      size="sm"
                    >
                      <LuTrash2 /> Delete
                    </Button>
                  </HStack>
                </HStack>
              </Flex>
            ))}
          </Stack>
        </Box>
      )}

      {/* Shared Projects Section */}
      {projectData.shared.length > 0 && (
        <Box>
          <Text fontSize="xl" fontWeight="bold" mb={4}>Shared Projects</Text>
          <Stack spacing={4}>
            {projectData.shared.map((project) => (
              <Flex
                key={project.id}
                p={4}
                borderWidth="1px"
                borderRadius="lg"
                bg="white"
                boxShadow="sm"
                opacity={0.8}
              >
                <HStack spacing={4} w="full">
                  <Image
                    src={project.first_thumbnail}
                    fallback={
                      <MdImageNotSupported
                        size={100}
                        color="gray.500"
                        bg="gray.100"
                        p={2}
                      />
                    }
                    boxSize="100px"
                    objectFit="cover"
                    borderRadius="md"
                    onClick={() => navigate(`/project/${project.id}`)}
                    cursor="pointer"
                  />
                  <Stack flex={1} spacing={2}>
                    <HStack>
                      <Text fontWeight="bold">Name:</Text>
                      <Text
                        cursor="pointer"
                        onClick={() => navigate(`/project/${project.id}`)}
                        _hover={{ textDecoration: "underline" }}
                      >
                        {project.name}
                      </Text>
                    </HStack>
                    <HStack>
                      <Text fontWeight="bold">Type:</Text>
                      <Text>{project.type}</Text>
                    </HStack>
                    {project.iiif_url && (
                      <HStack>
                        <Text fontWeight="bold" fontSize="sm">IIIF URL:</Text>
                        <Text fontSize="sm" color="gray.500" maxW="400px" isTruncated>{project.iiif_url}</Text>
                      </HStack>
                    )}
                    <HStack>
                      {project.image_count > 0 && (
                        <>
                          <Text fontSize="sm" color="gray.600">{project.image_count} images</Text>
                          {iiifJobStatuses[project.id]?.status === "completed" && (
                            <FaCheckCircle color="var(--chakra-colors-green-600)" title="Download complete" />
                          )}
                          {project.transcribed_count > 0 && (
                            <Text fontSize="sm" color="green.600">· {project.transcribed_count} transcribed</Text>
                          )}
                        </>
                      )}
                      <Text
                        fontSize="sm"
                        color={project.content_count > 0 ? "blue.600" : "gray.500"}
                      >
                        {project.image_count > 0 ? "· " : ""}
                        {statsLoaded ? `${project.content_count ?? 0} rows in table` : "loading details…"}
                      </Text>
                    </HStack>
                    {project.transcription_models?.length > 0 && (
                      <HStack>
                        <Text fontWeight="bold" fontSize="xs">
                          {project.transcription_models.length > 1 ? "Models:" : "Model:"}
                        </Text>
                        <Text fontSize="xs" color="gray.600">
                          {project.transcription_models.map(modelLabel).join(", ")}
                        </Text>
                      </HStack>
                    )}
                    <Text fontSize="xs" color="gray.600">Red level: {describeRedLevel(project)}</Text>
                    <Text fontSize="sm" color="gray.600">Shared with you</Text>
                  </Stack>
                  <HStack alignItems="flex-start">
                    {project.type === "iiif" && (
                      <IiifProjectStatus
                        project={project}
                        jobStatus={iiifJobStatuses[project.id]}
                        onDownload={(confirm) => handleServerIiifDownload(project.id, confirm)}
                        onCancel={() => handleCancelIiifDownload(project.id)}
                      />
                    )}
                    <ProcessTableDialog
                      project={project}
                      onFinished={refreshProjects}
                    />
                  </HStack>
                </HStack>
              </Flex>
            ))}
          </Stack>
        </Box>
      )}

      {/* Loading spinner / no projects message */}
      {isLoadingProjects ? (
        <VStack colorPalette="teal" mt={8} spacing={3}>
          <Spinner size="lg" color="colorPalette.600" />
          <Text color="colorPalette.600">Loading projects...</Text>
        </VStack>
      ) : (
        projectData.owned.length === 0 &&
        projectData.shared.length === 0 && (
          <Text textAlign="center" color="gray.500" mt={8}>
            No projects found. Create your first project to get started.
          </Text>
        )
      )}
      {/* Conflict Dialog */}
      <Dialog.Root
        open={conflictDialog.open}
        onOpenChange={(e) => setConflictDialog((prev) => ({ ...prev, open: e.open }))}
        placement="center"
        motionPreset="slide-in-bottom"
      >
        <Portal>
          <Dialog.Backdrop />
          <Dialog.Positioner>
            <Dialog.Content>
              <Dialog.Header>
                <Dialog.Title>Project already has images</Dialog.Title>
              </Dialog.Header>
              <Dialog.Body>
                <Text>This project already has {conflictDialog.imageCount} downloaded image(s). What would you like to do?</Text>
              </Dialog.Body>
              <Dialog.Footer gap={2}>
                <Button variant="outline" onClick={() => setConflictDialog({ open: false, projectId: null, imageCount: 0 })}>Cancel</Button>
                <Button variant="outline" onClick={() => {
                  setConflictDialog({ open: false, projectId: null, imageCount: 0 });
                  handleServerIiifDownload(conflictDialog.projectId, "append");
                }}>Append after existing</Button>
                <Button colorPalette="red" onClick={() => {
                  setConflictDialog({ open: false, projectId: null, imageCount: 0 });
                  handleServerIiifDownload(conflictDialog.projectId, "restart");
                }}>Restart from page 1</Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>

      {/* Text actions dialog */}
      <Dialog.Root
        open={textActionsOpen}
        onOpenChange={(e) => setTextActionsOpen(e.open)}
        placement="center"
        motionPreset="slide-in-bottom"
      >
        <Portal>
          <Dialog.Backdrop />
          <Dialog.Positioner>
            <Dialog.Content>
              <Dialog.Header>
                <Dialog.Title>Advanced</Dialog.Title>
                <Dialog.CloseTrigger asChild><CloseButton size="sm" /></Dialog.CloseTrigger>
              </Dialog.Header>
              <Dialog.Body>
                <Stack spacing={4}>
                  <Text fontSize="sm" color="gray.600">
                    {selectedIds.length > 0
                      ? `Applies to the ${selectedIds.length} selected project(s).`
                      : "No projects selected - tick projects on the list to use the text actions."}
                  </Text>
                  <Stack spacing={3}>
                    <Text fontWeight="bold">Fix transcribed text</Text>
                    <Text fontSize="sm" color="gray.600">
                      For manuscripts transcribed with the wrong settings. Applied to
                      every transcribed page, including pages edited by hand.
                    </Text>
                    {textActionCheckbox("add", "Add the prayer separator ⏎ at the end of each page", "remove")}
                    {textActionCheckbox("remove", "Remove the prayer separator ⏎ from the end of each page", "add")}
                    {textActionCheckbox("strip", "Convert all rubric and function marks to plain text")}
                    <Button
                      alignSelf="flex-start"
                      colorPalette="purple"
                      loading={isApplyingTextActions}
                      disabled={selectedIds.length === 0 || !(textActions.add || textActions.remove || textActions.strip)}
                      onClick={handleApplyTextActions}
                    >
                      Apply
                    </Button>
                  </Stack>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">AI autofix</Text>
                    <Text fontSize="sm" color="gray.600">
                      Runs find/replace and the AI correction over the transcribed text of
                      the {selectedIds.length > 0 ? "selected" : "all"} project(s), in the background.
                      The model's own automatic copy is not changed.
                    </Text>
                    {aiJob?.running ? (
                      <HStack>
                        <Text fontSize="sm" color="purple.600">
                          Working… {aiJob.done}/{aiJob.total || "?"} pages, {aiJob.changed} changed
                        </Text>
                        <Button size="xs" variant="subtle" colorPalette="red" onClick={() => cancelBulkAiAutofix()}>
                          <FaStop /> Stop
                        </Button>
                      </HStack>
                    ) : (
                      <>
                        {aiJob?.status && (
                          <Text fontSize="sm" color={aiJob.status === "failed" ? "red.600" : "gray.600"}>
                            Last run: {aiJob.status} — {aiJob.done ?? 0}/{aiJob.total ?? 0} pages, {aiJob.changed ?? 0} changed
                            {aiJob.error ? ` (${aiJob.error})` : ""}
                          </Text>
                        )}
                        <Button alignSelf="flex-start" colorPalette="purple" onClick={handleStartAiAutofix}>
                          Send {selectedIds.length > 0 ? `selected (${selectedIds.length})` : "all projects"} to AI autofix
                        </Button>
                      </>
                    )}
                  </Stack>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">Layout analysis</Text>
                    <Text fontSize="sm" color="gray.600">
                      Analyses every page of the selected manuscripts (no AI; pages already analysed, e.g. by a
                      transcription, are reused), groups the pages into layout types and prepares the summary
                      table. Manuscripts are worked through one after another; open a manuscript and use
                      &quot;Manuscript layout&quot; to see the result and download it (CSV + diagrams).
                    </Text>
                    <Checkbox.Root checked={layoutForce} onCheckedChange={(e) => setLayoutForce(!!e.checked)}>
                      <Checkbox.HiddenInput />
                      <Checkbox.Control><Checkbox.Indicator /></Checkbox.Control>
                      <Checkbox.Label>Re-analyse pages that already have an analysis</Checkbox.Label>
                    </Checkbox.Root>
                    <Button
                      alignSelf="flex-start"
                      colorPalette="blue"
                      loading={isQueueingLayout}
                      disabled={selectedIds.length === 0}
                      onClick={handleQueueLayout}
                    >
                      Queue layout analysis {selectedIds.length > 0 ? `of selected (${selectedIds.length})` : ""}
                    </Button>
                    {layoutJobs.length > 0 && (
                      <Stack gap={0} fontSize="sm">
                        {layoutJobs.slice(0, 12).map((j) => (
                          <Text key={j.id} color={j.status === "failed" ? "red.600" : j.status === "running" ? "blue.600" : "gray.600"}>
                            {j.project_name || `#${j.project_id}`}: {j.status === "pending" ? "queued" : j.status}
                            {j.status === "running" ? ` – page ${j.done}/${j.total || "?"}` : ""}
                            {j.error ? ` (${j.error})` : ""}
                          </Text>
                        ))}
                      </Stack>
                    )}
                  </Stack>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">Clear transcription</Text>
                    <Text fontSize="sm" color="gray.600">
                      Clears the manual transcription; the automatic (model) copy is kept.
                      {selectedIds.length === 0 ? " With nothing selected, this covers all your projects." : ""}
                    </Text>
                    <Button
                      alignSelf="flex-start"
                      variant="outline"
                      colorPalette="orange"
                      loading={isClearingSelected}
                      onClick={() => { setTextActionsOpen(false); handleClearTranscriptionsBulk(); }}
                    >
                      Clear transcription {selectedIds.length > 0 ? `of selected (${selectedIds.length})` : "of all"}
                    </Button>
                  </Stack>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">Convert tables</Text>
                    <Text fontSize="sm" color="gray.600">
                      Converts the saved table of the selected projects to another structure
                      (Cantus Index → eCatalogus, eCatalogus ↔ Usuarium).
                    </Text>
                    <Select.Root
                      collection={structureCollection}
                      value={[convertTarget]}
                      onValueChange={(details) => setConvertTarget(details.value[0])}
                      maxW="280px"
                    >
                      <Select.HiddenSelect />
                      <Select.Control>
                        <Select.Trigger>
                          <Select.ValueText placeholder="Convert to…" />
                        </Select.Trigger>
                        <Select.IndicatorGroup>
                          <Select.Indicator />
                        </Select.IndicatorGroup>
                      </Select.Control>
                      <Select.Positioner>
                        <Select.Content>
                          {structureCollection.items.map((item) => (
                            <Select.Item item={item} key={item.value}>
                              {item.label}
                              <Select.ItemIndicator />
                            </Select.Item>
                          ))}
                        </Select.Content>
                      </Select.Positioner>
                    </Select.Root>
                    {selectedIds.length > 0 && (() => {
                      const plan = planTableConversion(selectedProjects, convertTarget);
                      return (
                        <Text fontSize="sm" color="gray.600">
                          {plan.convert.length} will be converted
                          {plan.same.length > 0 ? `, ${plan.same.length} already in this structure` : ""}
                          {plan.unsupported.length > 0
                            ? `, ${plan.unsupported.length} cannot be converted (${[...new Set(plan.unsupported.map((p) => STRUCTURE_LABELS[structureOf(p)]))].join(", ")} → ${STRUCTURE_LABELS[convertTarget]} has no mapping)`
                            : ""}
                          .
                        </Text>
                      );
                    })()}
                    {convertProgress && (
                      <Text fontSize="sm" color="purple.600">
                        Converting… {convertProgress.done}/{convertProgress.total}
                      </Text>
                    )}
                    <Button
                      alignSelf="flex-start"
                      colorPalette="purple"
                      loading={!!convertProgress}
                      disabled={
                        selectedIds.length === 0 ||
                        planTableConversion(selectedProjects, convertTarget).convert.length === 0
                      }
                      onClick={handleConvertTables}
                    >
                      Convert {selectedIds.length > 0 ? `selected (${selectedIds.length})` : "selected"} to {STRUCTURE_LABELS[convertTarget]}
                    </Button>
                  </Stack>
                </Stack>
              </Dialog.Body>
              <Dialog.Footer gap={2}>
                <Button variant="outline" onClick={() => setTextActionsOpen(false)}>Close</Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>

      {/* Export CSV Dialog */}
      <Dialog.Root
        open={isExportDialogOpen}
        onOpenChange={(e) => setIsExportDialogOpen(e.open)}
        placement="center"
        motionPreset="slide-in-bottom"
      >
        <Portal>
          <Dialog.Backdrop />
          <Dialog.Positioner>
            <Dialog.Content>
              <Dialog.Header>
                <Dialog.Title>Export CSV</Dialog.Title>
                <Dialog.CloseTrigger asChild>
                  <CloseButton size="sm" />
                </Dialog.CloseTrigger>
              </Dialog.Header>
              <Dialog.Body>
                <Stack spacing={3}>
                  <Text>What would you like to download?</Text>
                  <Text fontSize="sm" color="gray.600">
                    <strong>Transcriptions</strong> — the original transcribed
                    text of every page, one row per page.
                  </Text>
                  <Text fontSize="sm" color="gray.600">
                    <strong>Project tables</strong> — the data tables saved on
                    the server, one row per table row, across all your projects.
                  </Text>
                </Stack>
              </Dialog.Body>
              <Dialog.Footer gap={2}>
                <Button variant="outline" onClick={() => setIsExportDialogOpen(false)}>
                  Cancel
                </Button>
                <Button variant="outline" onClick={() => handleExportCSV("transcriptions")}>
                  <FaFileCsv /> Transcriptions
                </Button>
                <Button onClick={() => handleExportCSV("tables")}>
                  <FaFileCsv /> Project tables
                </Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>

      {/* Share Project Dialog */}
      <Dialog.Root
        open={isShareDialogOpen}
        onOpenChange={(e) => setIsShareDialogOpen(e.open)}
        placement="center"
        motionPreset="slide-in-bottom"
        unmountOnExit
      >
        <Portal>
          <Dialog.Backdrop />
          <Dialog.Positioner>
            <Dialog.Content>
              <Dialog.Header>
                <Dialog.Title>Share Project: {sharingProject?.name}</Dialog.Title>
                <Dialog.CloseTrigger asChild>
                  <CloseButton size="sm" />
                </Dialog.CloseTrigger>
              </Dialog.Header>
              <Dialog.Body>
                <Text mb={4}>Select users to share this project with:</Text>
                <VStack align="start" spacing={2}>
                  {users.filter(user => user.id !== currentUser?.id).map((user) => (
                    <HStack key={user.id} as="label" cursor="pointer">
                      <input
                        type="checkbox"
                        checked={selectedUsers.includes(user.id)}
                        onChange={(e) => {
                          if (e.target.checked) {
                            setSelectedUsers([...selectedUsers, user.id]);
                          } else {
                            setSelectedUsers(selectedUsers.filter(id => id !== user.id));
                          }
                        }}
                      />
                      <HStack>
                        <Text>{user.username}</Text>
                        {user.is_admin && <Badge>Admin</Badge>}
                      </HStack>
                    </HStack>
                  ))}
                </VStack>
              </Dialog.Body>
              <Dialog.Footer>
                <Button variant="outline" onClick={() => setIsShareDialogOpen(false)}>
                  Cancel
                </Button>
                <Button onClick={handleConfirmShare} disabled={selectedUsers.length === 0}>
                  Share Project
                </Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>
    </Box>
  );
};

export default ProjectList;
