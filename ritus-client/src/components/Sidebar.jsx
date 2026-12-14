import {
  Dialog,
  CloseButton,
  Box,
  Flex,
  Text,
  Button,
  Input,
  Stack,
  Image,
  Link,
  Editable,
  FileUpload,
  Tabs,
  Portal,
  Popover,
  HStack,
  Progress,
  Select,
  RadioGroup,
  Checkbox,
} from "@chakra-ui/react";
import { RiFileEditFill } from "react-icons/ri";
import { LuUpload, LuFolder, LuLayoutTemplate, LuRuler, LuLayoutGrid, LuScale } from "react-icons/lu";
import { GiFeather } from "react-icons/gi";
import { FaRegTrashAlt, FaDownload, FaStop } from "react-icons/fa";
import { TiArrowBack } from "react-icons/ti";
import { useState, useEffect, useRef, useMemo } from "react";
import {
  updateProject,
  fetchProject,
  updateImage,
  uploadImages,
  deleteImage,
  fetchImages,
  startIiifDownload,
  getIiifDownloadStatus,
  cancelIiifDownload,
  resetIiifJob,
  startBatchTranscribe,
  getBatchTranscribeStatus,
  cancelBatchTranscribe,
  overwriteImageWithAuto,
} from "../apiUtils";
import { useNavigate } from "react-router-dom";
import { toaster } from "@/components/ui/toaster";
import { SERVER_URL } from "../config";
import { levenshteinDistance } from "../utils/levenshtein";
import { ProgressBar } from "@/components/ui/progress";
import IiifDownloader from "./IiifDownloader";
import Transcribe from "./Transcribe";
import RedSensitivityControl from "./RedSensitivityControl";
import ProjectRedLevel from "./ProjectRedLevel";
import ColumnSensitivitySlider from "./ColumnSensitivitySlider";
import {
  DEFAULT_RED_SENSITIVITY,
  sensitivityToThreshold,
} from "../utils/redSensitivity";
import {
  DEFAULT_COLUMN_SENSITIVITY,
  sensitivityToColumnGapRatio,
} from "../utils/columnSensitivity";
import TranscriptionEditor from "./TranscriptionEditor";
import LayoutAnalysisDialog from "./LayoutAnalysisDialog";
import ManuscriptLayoutDialog from "./ManuscriptLayoutDialog";
import PhotogrammetryDialog from "./PhotogrammetryDialog";
import { fmtScale } from "../utils/layoutFormat";
import AIAutoFixModal from "./AIAutoFixModal";
import ClaudeModelNote from "./ClaudeModelNote";
import DeviceStatusBadge from "./DeviceStatusBadge";
import { useJobPacing, formatDuration } from "../utils/useJobPacing";
import { modelLabel, isClaudeModel, DEFAULT_MODEL, AUTO_MODEL } from "../utils/modelLabels";
import ModelSelect from "./ModelSelect";
import ModelEvaluationDialog from "./ModelEvaluationDialog";
import { bestModel, formatQuality, useBestModelDefault } from "../utils/modelQuality";


const Sidebar = ({
  project,
  setProject,
  images,
  setImages,
  mainImage,
  setMainImage,
  projectId,
}) => {
  const selectedImage =
    images.find((img) => img.original === mainImage) || null;
  const navigate = useNavigate();
  const [isUploading, setIsUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [isIiifDownloaderOpen, setIsIiifDownloaderOpen] = useState(false);
  // Server-side IIIF background download
  const [iiifJob, setIiifJob] = useState(null);  // {status, current_page, total_pages, error_message}
  const [iiifConflict, setIiifConflict] = useState(false);
  const iiifPollRef = useRef(null);
  const [transcriptionText, setTranscriptionText] = useState(
    selectedImage?.transcribed_text || ""
  );
  const [isAIAutoFixOpen, setIsAIAutoFixOpen] = useState(false);
  // Layout analysis / photogrammetry dialogs (both work on the selected image)
  const [layoutOpen, setLayoutOpen] = useState(false);
  const [photoOpen, setPhotoOpen] = useState(false);
  const [layoutRefresh, setLayoutRefresh] = useState(0);
  const [manuscriptLayoutOpen, setManuscriptLayoutOpen] = useState(false);
  // Background transcription job
  const [transcribeJob, setTranscribeJob] = useState(null);
  const [transcribeDialogOpen, setTranscribeDialogOpen] = useState(false);
  const [transcribeModel, setTranscribeModel] = useState(DEFAULT_MODEL);
  const isClaude = isClaudeModel(transcribeModel);
  const modelQuality = project?.model_quality || null;
  const markModelTouched = useBestModelDefault(modelQuality, setTranscribeModel);
  const [modelEvalOpen, setModelEvalOpen] = useState(false);
  const bestOfProject = bestModel(modelQuality);
  const [transcribeMode, setTranscribeMode] = useState("skip");
  const [ignoreEdges, setIgnoreEdges] = useState(true);
  const [addPageBreak, setAddPageBreak] = useState(true);
  const [enhancedMultiColumn, setEnhancedMultiColumn] = useState(false);
  const [autofixErrors, setAutofixErrors] = useState(true);
  const [aiCorrect, setAiCorrect] = useState(false);
  const [redSensitivity, setRedSensitivity] = useState(DEFAULT_RED_SENSITIVITY);
  const [redAuto, setRedAuto] = useState(true);
  const [columnSensitivity, setColumnSensitivity] = useState(DEFAULT_COLUMN_SENSITIVITY);
  const [transcribeRangeFrom, setTranscribeRangeFrom] = useState(1);
  const [transcribeRangeTo, setTranscribeRangeTo] = useState(1);
  const [transcribeStarting, setTranscribeStarting] = useState(false);
  const transcribePollRef = useRef(null);
  const { avgSeconds: transcribeAvgSeconds, etaSeconds: transcribeEtaSeconds } = useJobPacing(
    transcribeJob?.status === "running",
    transcribeJob?.current_image ?? 0,
    transcribeJob?.total_images ?? 0
  );

  // Sync transcriptionText when selectedImage changes
  useEffect(() => {
    const newText = selectedImage?.transcribed_text || "";
    console.log("Syncing transcriptionText:", {
      selectedImageId: selectedImage?.id,
      newText,
      previousText: transcriptionText,
    });
    setTranscriptionText(newText);
  }, [selectedImage]);

  // Debug logging for selectedImage and mainImage
  /*
  useEffect(() => {
    console.log("Sidebar state update:", {
      selectedImage: {
        id: selectedImage?.id,
        transcribed_text: selectedImage?.transcribed_text,
        original: selectedImage?.original,
      },
      mainImage,
      images: images.map((img) => ({
        id: img.id,
        original: img.original,
        transcribed_text: img.transcribed_text,
      })),
      transcriptionText,
    });
  }, [selectedImage, mainImage, images, transcriptionText]);
  */

  console.log("Sidebar projectId:", projectId); // Debug log

  // Load initial IIIF job status + poll while running
  useEffect(() => {
    if (!projectId) return;
    getIiifDownloadStatus(projectId)
      .then((s) => setIiifJob(s.status !== "none" ? s : null))
      .catch(() => {});
    getBatchTranscribeStatus(projectId)
      .then((s) => setTranscribeJob(s.status !== "none" ? s : null))
      .catch(() => {});
  }, [projectId]);

  useEffect(() => {
    const totalImages = Math.max(1, images.length || 1);
    setTranscribeRangeFrom(1);
    setTranscribeRangeTo(totalImages);
  }, [images.length, transcribeDialogOpen]);

  useEffect(() => {
    if (!(["running", "pending"].includes(iiifJob?.status))) {
      clearInterval(iiifPollRef.current);
      iiifPollRef.current = null;
      return;
    }
    if (iiifPollRef.current) return;
    iiifPollRef.current = setInterval(async () => {
      try {
        const s = await getIiifDownloadStatus(projectId);
        setIiifJob(s.status !== "none" ? s : null);
        if (s.status === "completed" || s.status === "failed" || s.status === "cancelled") {
          clearInterval(iiifPollRef.current);
          iiifPollRef.current = null;
          if (s.status === "completed") {
            fetchImages(projectId).then((imgs) => {
              setImages(imgs);
              if (!mainImage && imgs.length > 0) setMainImage(imgs[0].original);
            });
          }
        }
      } catch { /* transient poll failure; retry on next tick */ }
    }, 3000);
    return () => {
      clearInterval(iiifPollRef.current);
      iiifPollRef.current = null;
    };
  }, [iiifJob?.status]);

  useEffect(() => {
    if (!([ "running", "pending" ].includes(transcribeJob?.status))) {
      clearInterval(transcribePollRef.current);
      transcribePollRef.current = null;
      return;
    }
    if (transcribePollRef.current) return;
    transcribePollRef.current = setInterval(async () => {
      try {
        const s = await getBatchTranscribeStatus(projectId);
        setTranscribeJob(s.status !== "none" ? s : null);
        if (["completed", "failed", "cancelled"].includes(s.status)) {
          clearInterval(transcribePollRef.current);
          transcribePollRef.current = null;
          if (s.status === "completed") {
            fetchImages(projectId).then((imgs) => {
              setImages(imgs);
              if (!mainImage && imgs.length > 0) setMainImage(imgs[0].original);
            });
          }
        }
      } catch { /* transient poll failure; retry on next tick */ }
    }, 3000);
    return () => {
      clearInterval(transcribePollRef.current);
      transcribePollRef.current = null;
    };
  }, [transcribeJob?.status]);

  const handleServerIiifDownload = async (confirm = null) => {
    if (!project?.iiif_url) return;
    try {
      const { status, data } = await startIiifDownload(projectId, confirm);
      if (status === 409 && data.conflict) {
        setIiifConflict(true);
        return;
      }
      if (status === 409 && !data.conflict) {
        toaster.create({ title: "Already running", description: data.error, type: "warning", duration: 3000 });
        return;
      }
      setIiifJob({ status: "running", current_page: 0, total_pages: 0 });
      toaster.create({ title: "Download started in background", description: `Starting from page ${data.start_page}`, type: "success", duration: 3000 });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleCancelServerIiif = async () => {
    try {
      await cancelIiifDownload(projectId);
      setIiifJob((prev) => prev ? { ...prev, status: "cancelled" } : prev);
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  const handleProjectUpdate = async (field, value) => {
    const response = await updateProject(project.id, { [field]: value });
    if (response) setProject({ ...project, [field]: value });
  };

  const handleTranscriptionUpdate = async () => {
    if (!selectedImage) {
      toaster.create({
        title: "Save Error",
        description: "No image selected for saving transcription.",
        type: "error",
        duration: 5000,
      });
      return;
    }
    try {
      console.log("Saving transcription:", {
        imageId: selectedImage.id,
        transcriptionText,
      });
      const response = await updateImage(selectedImage.id, {
        transcribed_text: transcriptionText,
      });
      if (response) {
        setImages(
          images.map((img) =>
            img.id === selectedImage.id
              ? {
                  ...img,
                  transcribed_text: transcriptionText,
                  line_count: transcriptionText.split("\n").length,
                  // Saving an empty text clears the protection on the server.
                  human_edited: !!response.image?.human_edited,
                }
              : img
          )
        );
        toaster.create({
          title: "Transcription Saved",
          description: "Transcription updated successfully.",
          type: "success",
          duration: 5000,
        });
      } else {
        throw new Error("No response from server");
      }
    } catch (error) {
      console.error("Transcription save error:", error);
      toaster.create({
        title: "Save Error",
        description: `Failed to save transcription: ${
          error.message || "Server error"
        }`,
        type: "error",
        duration: 5000,
      });
    }
  };

  const handleAIAutoFixSave = async (aiFixedText) => {
    if (!selectedImage) {
      toaster.create({
        title: "Save Error",
        description: "No image selected for saving AI-fixed transcription.",
        type: "error",
        duration: 5000,
      });
      return;
    }
    try {
      console.log("Saving AI-fixed text:", {
        aiFixedText,
        selectedImageId: selectedImage?.id,
      });
      const response = await updateImage(selectedImage.id, {
        transcribed_text: aiFixedText,
      });
      setImages(
        images.map((img) =>
          img.id === selectedImage.id
            ? {
                ...img,
                transcribed_text: aiFixedText,
                line_count: aiFixedText.split("\n").length,
                human_edited: !!response?.image?.human_edited,
              }
            : img
        )
      );
      setTranscriptionText(aiFixedText);
      setIsAIAutoFixOpen(false);
      toaster.create({
        title: "AI Fix Saved",
        description: "AI-fixed transcription saved successfully.",
        type: "success",
        duration: 5000,
      });
    } catch (error) {
      console.error("AI Auto Fix save error:", error);
      toaster.create({
        title: "Save Error",
        description: `Failed to save AI-fixed transcription: ${
          error.message || "Server error"
        }`,
        type: "error",
        duration: 5000,
      });
    }
  };

  const handleUpload = async (e) => {
    const files = e.target.files;
    if (!files || files.length === 0) return;
    if (isUploading) return;
    if (!projectId) {
      toaster.create({
        title: "Upload Error",
        description: "Project ID is missing. Please select a project first.",
        type: "error",
        duration: 5000,
      });
      return;
    }

    setIsUploading(true);
    setUploadProgress(0); // Reset progress

    const formData = new FormData();
    Array.from(files).forEach((file) => formData.append("images", file));
    try {
      const data = await uploadImages(projectId, formData, setUploadProgress);
      if (data && data.files) {
        const updatedImages = await fetchImages(projectId);
        setImages(updatedImages);
        if (!mainImage && updatedImages.length > 0) {
          setMainImage(updatedImages[0].original);
        }
      }
    } catch (error) {
      toaster.create({
        title: "Upload Error",
        description: error.message || "Failed to upload images",
        type: "error",
        duration: 5000,
      });
    } finally {
      setIsUploading(false);
      setUploadProgress(0);
    }
  };

  const handleDeleteAll = async () => {
    if (!projectId) {
      toaster.create({
        title: "Delete Error",
        description: "Project ID is missing. Please select a project first.",
        type: "error",
        duration: 5000,
      });
      return;
    }

    try {
      await Promise.all(images.map((img) => deleteImage(img.id)));
      setImages([]);
      setMainImage(null);
      // Fully delete the IIIF job record so Resume can't pick up a stale page offset
      try { await resetIiifJob(projectId); } catch { /* nothing to reset */ }
      setIiifJob(null);
    } catch {
      toaster.create({
        title: "Delete Error",
        description: "Failed to delete all images",
        type: "error",
        duration: 5000,
      });
    }
  };

  const handleIiifDownload = () => {
    if (!project?.iiif_url) {
      toaster.create({
        title: "IIIF Error",
        description: "No IIIF URL available for this project.",
        type: "error",
        duration: 5000,
      });
      return;
    }
    setIsIiifDownloaderOpen(true);
  };

  const handleStartBatchTranscribe = async () => {
    const rangeFrom = Number(transcribeRangeFrom);
    const rangeTo = Number(transcribeRangeTo);
    if (transcribeMode === "range") {
      if (!Number.isInteger(rangeFrom) || !Number.isInteger(rangeTo) || rangeFrom < 1 || rangeTo < rangeFrom || rangeTo > images.length) {
        toaster.create({
          title: "Invalid range",
          description: `Choose a valid page range between 1 and ${images.length}.`,
          type: "error",
          duration: 5000,
        });
        return;
      }
    }

    setTranscribeStarting(true);
    try {
      await startBatchTranscribe(
        projectId,
        transcribeModel,
        transcribeMode,
        ignoreEdges,
        transcribeMode === "range" ? rangeFrom : null,
        transcribeMode === "range" ? rangeTo : null,
        addPageBreak,
        sensitivityToThreshold(redSensitivity),
        enhancedMultiColumn,
        sensitivityToColumnGapRatio(columnSensitivity),
        !isClaude && autofixErrors,
        !isClaude && aiCorrect,
        !isClaude && redAuto
      );
      setTranscribeJob({
        status: "running",
        current_image: 0,
        total_images: transcribeMode === "range" ? rangeTo - rangeFrom + 1 : images.length,
      });
      setTranscribeDialogOpen(false);
      toaster.create({ title: "Transcription started", description: "Running in background — you can close the browser.", type: "success", duration: 4000 });
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    } finally {
      setTranscribeStarting(false);
    }
  };

  const handleCancelBatchTranscribe = async () => {
    try {
      await cancelBatchTranscribe(projectId);
      setTranscribeJob((prev) => prev ? { ...prev, status: "cancelled" } : prev);
    } catch (e) {
      toaster.create({ title: "Error", description: e.message, type: "error", duration: 5000 });
    }
  };

  // A new scale changes the selected image and, usually, the manuscript's
  // defaults: refresh both, and the open layout dialog's mm values.
  const handleScaleSaved = (res) => {
    if (!res) return;
    setImages((imgs) =>
      imgs.map((img) =>
        img.id === res.image_id
          ? { ...img, phys_width_mm: res.phys_width_mm, phys_height_mm: res.phys_height_mm, px_per_mm: res.px_per_mm, scale_source: res.scale_source }
          : img
      )
    );
    if (project?.id) fetchProject(project.id).then((p) => p && setProject(p)).catch(() => {});
    setLayoutRefresh((n) => n + 1);
  };

  const handleTranscribeClose = () => {
    fetchImages(projectId).then((updatedImages) => {
      setImages(updatedImages);
      if (!mainImage && updatedImages.length > 0) {
        setMainImage(updatedImages[0].original);
      }
    });
  };

  const handleIiifDownloaderClose = () => {
    setIsIiifDownloaderOpen(false);
    fetchImages(projectId).then((updatedImages) => {
      setImages(updatedImages);
      if (!mainImage && updatedImages.length > 0) {
        setMainImage(updatedImages[0].original);
      }
    });
  };

  // Levenshtein distance between the model's own output and what is
  // currently in the editor (live, not just the last saved transcribed_text),
  // so the number tracks manual edits as they happen.
  const autoTranscribedText = selectedImage?.auto_transcribed_text || "";
  const canCompareWithAuto = !!selectedImage?.auto_transcribed_text;
  const autoDiffDistance = useMemo(
    () => (canCompareWithAuto ? levenshteinDistance(autoTranscribedText, transcriptionText) : null),
    [autoTranscribedText, transcriptionText, canCompareWithAuto]
  );

  const handleOpenAutoCompare = () => {
    if (!selectedImage || !canCompareWithAuto) return;
    const params = new URLSearchParams();
    params.set("a", autoTranscribedText);
    params.set("b", transcriptionText || "");
    const url = `${SERVER_URL}/levenshtein-diff.html#${params.toString()}`;
    window.open(url, `ritus-diff-${selectedImage.id}`, "width=1100,height=800");
  };

  // Dangerous on purpose: discards whatever is in the human transcription and
  // replaces it with the model's own output. Requires explicit confirmation.
  const handleOverwriteWithAuto = async () => {
    if (!selectedImage || !canCompareWithAuto) return;
    if (
      !window.confirm(
        "Overwrite the human transcription of this page with the automatic (model) transcription?\n\n" +
        "Any manual edits on this page will be discarded. This cannot be undone."
      )
    ) {
      return;
    }
    try {
      const result = await overwriteImageWithAuto(selectedImage.id);
      const newText = result.image.transcribed_text;
      setImages(
        images.map((img) =>
          img.id === selectedImage.id
            ? { ...img, transcribed_text: newText, human_edited: false, line_count: result.image.line_count }
            : img
        )
      );
      setTranscriptionText(newText);
      toaster.create({
        title: "Transcription overwritten",
        description: "The human transcription was replaced with the automatic result.",
        type: "success",
        duration: 4000,
      });
    } catch {
      // overwriteImageWithAuto already shows an error toast
    }
  };

  return (
    <Box
      w="400px"
      bg="gray.50"
      p={4}
      h="100vh"
      display="flex"
      flexDir="column"
      overflow="hidden"
    >
      <Image
        src="/logo.svg"
        alt="Logo"
        maxHeight="60px"
        maxWidth="160px"
        mb={4}
        cursor="pointer"
        onClick={() => navigate("/")}
      />
      <Link
        onClick={() => navigate("/")}
        color="blue.500"
        mb={4}
        display="inline-flex"
        alignItems="center"
        gap={1} // adds spacing between icon and text
      >
        <TiArrowBack />Back to the Projects list
      </Link>
      <Tabs.Root
        defaultValue="project"
        display="flex"
        flexDir="column"
        flex="1"
        minH={0}
      >
        <Tabs.List>
          <Tabs.Trigger value="project">
            <LuFolder /> Project
          </Tabs.Trigger>
          <Tabs.Trigger value="transcription">
            <GiFeather /> Transcription
          </Tabs.Trigger>
          <Tabs.Indicator />
        </Tabs.List>
        <Tabs.Content
          value="project"
          flex="1"
          minH={0}
          overflowY="auto"
        >
          {project && (
                <Stack spacing={3}>
                  <Flex align="center">
                    <Text fontWeight="bold" minW="80px">
                      Name:
                    </Text>
                    <Editable.Root
                      defaultValue={project.name}
                      onValueChange={(e) =>
                        handleProjectUpdate("name", e.value)
                      }
                    >
                      <Editable.Preview />
                      <Editable.Input />
                    </Editable.Root>
                  </Flex>
                  <Flex align="center">
                    <Text fontWeight="bold" minW="80px">
                      Type:
                    </Text>
                    <Text>{project.type}</Text>
                  </Flex>
                  <Flex align="center" gap={2}>
                    <Text fontWeight="bold" minW="80px">
                      IIIF URL:
                    </Text>
                    <Text w="250px">{project.iiif_url || "N/A"}</Text>
                  </Flex>
                  <Stack spacing={1} bg="white" borderWidth="1px" borderRadius="md" p={3}>
                    <Flex align="center">
                      <Text fontWeight="bold" minW="80px">Images:</Text>
                      <Text fontSize="sm">
                        {project.image_count ?? 0}
                        {project.image_count > 0 && (
                          <Text as="span" color="green.600">
                            {" "}· {project.transcribed_count ?? 0} transcribed
                          </Text>
                        )}
                      </Text>
                    </Flex>
                    <Flex align="center">
                      <Text fontWeight="bold" minW="80px">Table:</Text>
                      <Text fontSize="sm" color={project.content_count > 0 ? "blue.600" : "gray.500"}>
                        {project.content_count ?? 0} row(s)
                      </Text>
                    </Flex>
                    {project.transcription_models?.length > 0 && (
                      <Flex align="start">
                        <Text fontWeight="bold" minW="80px">
                          {project.transcription_models.length > 1 ? "Models:" : "Model:"}
                        </Text>
                        <Text fontSize="sm">
                          {project.transcription_models.map(modelLabel).join(", ")}
                        </Text>
                      </Flex>
                    )}
                    <Flex align="center" gap={2}>
                      <Text fontWeight="bold" minW="80px">Leaf:</Text>
                      <Text fontSize="sm" color={project.page_width_mm ? "black" : "gray.500"} flex="1">
                        {project.page_width_mm && project.page_height_mm
                          ? `${Math.round(project.page_height_mm)} × ${Math.round(project.page_width_mm)} mm (h × w)`
                          : "not measured"}
                      </Text>
                    </Flex>
                    <Flex align="center" gap={2}>
                      <Text fontWeight="bold" minW="80px">Scale:</Text>
                      <Text fontSize="sm" color={project.px_per_mm ? "black" : "gray.500"} flex="1">
                        {project.px_per_mm ? fmtScale(project.px_per_mm) : "–"}
                        {selectedImage?.px_per_mm && project.px_per_mm && Math.abs(selectedImage.px_per_mm - project.px_per_mm) > 0.005 && (
                          <Text as="span" color="gray.500"> · this page {fmtScale(selectedImage.px_per_mm)}</Text>
                        )}
                      </Text>
                      <Button
                        size="xs"
                        variant="outline"
                        disabled={!selectedImage}
                        onClick={() => setPhotoOpen(true)}
                        title="Measure the leaf and the image scale on the selected page"
                      >
                        <LuRuler /> Photogrammetry
                      </Button>
                    </Flex>
                    <Flex align="center">
                      <ProjectRedLevel
                        project={project}
                        size="xs"
                        fontSize="md"
                        onChanged={() => fetchProject(project.id).then((p) => setProject(p))}
                      />
                    </Flex>
                    {project.is_owner && project.shared_users?.length > 0 && (
                      <Flex align="center">
                        <Text fontWeight="bold" minW="80px">Shared:</Text>
                        <Text fontSize="sm">
                          with {project.shared_users.length} user(s)
                        </Text>
                      </Flex>
                    )}
                    {!project.is_owner && (
                      <Text fontSize="xs" color="gray.500">Shared with you</Text>
                    )}
                  </Stack>
                  <HStack gap={2} align="stretch">
                    <FileUpload.Root maxFiles={10} flex="1" width="auto">
                      <FileUpload.HiddenInput
                        onChange={handleUpload}
                        disabled={isUploading || !projectId}
                      />
                      <FileUpload.Trigger asChild>
                        <Button
                          size="sm"
                          variant="subtle"
                          width="100%"
                          isLoading={isUploading}
                          disabled={!projectId}
                        >
                          <LuUpload /> Upload New Images
                        </Button>
                      </FileUpload.Trigger>
                    </FileUpload.Root>
                    <Button
                      size="sm"
                      variant="subtle"
                      flex="1"
                      disabled={!selectedImage}
                      onClick={() => setLayoutOpen(true)}
                      title="Segment the selected page: columns, lines, ruling, written space, margins"
                    >
                      <LuLayoutTemplate /> Analyze layout
                    </Button>
                  </HStack>
                  <Button
                    size="sm"
                    variant="subtle"
                    width="100%"
                    disabled={!projectId}
                    onClick={() => setManuscriptLayoutOpen(true)}
                    title="Analyse every page, group the pages into layout types (A, B, ...) and get the summary table (CSV + diagrams)"
                  >
                    <LuLayoutGrid /> Manuscript layout (all pages)
                  </Button>
                  <Button
                    size="sm"
                    variant="subtle"
                    width="100%"
                    disabled={!projectId || images.length === 0}
                    onClick={() => setModelEvalOpen(true)}
                    title="Transcribe a representative page with a reference model and every chosen model, and rate each model's quality on this manuscript"
                  >
                    <LuScale /> Automatic model selection
                  </Button>
                  {project?.model_eval_job ? (
                    <Text fontSize="xs" color="purple.600">
                      Comparing models… {project.model_eval_job.phase || ""}
                      {project.model_eval_job.total ? ` (${project.model_eval_job.done}/${project.model_eval_job.total})` : ""}
                    </Text>
                  ) : bestOfProject ? (
                    <Text fontSize="xs" color="gray.600">
                      Best model here: {modelLabel(bestOfProject.model)}{" "}
                      <Text as="span" color="gray.500">{formatQuality(bestOfProject.quality)}</Text>
                    </Text>
                  ) : null}
                  {isUploading && (
                    <Box width="100%">
                      <ProgressBar 
                        value={uploadProgress} 
                        size="sm" 
                        colorPalette="blue" 
                        label="Uploading..."
                        showValueText
                      />
                    </Box>
                  )}
                  <Button
                    size="sm"
                    variant="subtle"
                    onClick={handleIiifDownload}
                    disabled={!project?.iiif_url || isUploading}
                  >
                    <FaDownload />
                    Download IIIF
                  </Button>
                  {/* Server-side background download */}
                  {project?.iiif_url && (
                    <>
                      {(!iiifJob || iiifJob.status === "none") && (
                        <Button
                          size="sm"
                          variant="subtle"
                          onClick={() => handleServerIiifDownload()}
                          disabled={isUploading}
                        >
                          <FaDownload /> Download IIIF in background
                        </Button>
                      )}
                      {iiifJob?.status === "running" && (
                        <Stack spacing={1}>
                          <Text fontSize="xs" color="blue.600">Background download…</Text>
                          <Progress.Root value={iiifJob.total_pages > 0 ? Math.round((iiifJob.current_page / iiifJob.total_pages) * 100) : 0} maxW="220px">
                            <HStack gap="3">
                              <Progress.Track flex="1">
                                <Progress.Range />
                              </Progress.Track>
                              <Progress.ValueText>{iiifJob.current_page}/{iiifJob.total_pages || "?"}</Progress.ValueText>
                            </HStack>
                          </Progress.Root>
                          <Button size="xs" variant="subtle" colorPalette="red" onClick={handleCancelServerIiif}>
                            <FaStop /> Stop
                          </Button>
                        </Stack>
                      )}
                      {iiifJob?.status === "failed" && (
                        <Stack spacing={1}>
                          <Text fontSize="xs" color="red.600">Error: {iiifJob.error_message}</Text>
                          <Button size="xs" variant="subtle" onClick={() => handleServerIiifDownload()}>
                            <FaDownload /> Retry
                          </Button>
                        </Stack>
                      )}
                      {iiifJob?.status === "cancelled" && (
                        <Stack spacing={1}>
                          <Text fontSize="xs" color="orange.600">Stopped at {iiifJob.current_page}/{iiifJob.total_pages || "?"}.</Text>
                          <Button size="xs" variant="subtle" onClick={() => handleServerIiifDownload()}>
                            <FaDownload /> Resume
                          </Button>
                        </Stack>
                      )}
                      {iiifJob?.status === "completed" && (
                        <Text fontSize="xs" color="green.600">✓ All {iiifJob.total_pages} pages downloaded.</Text>
                      )}
                    </>
                  )}
                  {/* Background transcription */}
                  {(!transcribeJob || transcribeJob.status === "none") && (
                    <Button
                      size="sm"
                      variant="subtle"
                      disabled={!projectId || images.length === 0 || isUploading}
                      onClick={() => setTranscribeDialogOpen(true)}
                    >
                      <RiFileEditFill /> Transcribe All
                    </Button>
                  )}
                  {transcribeJob?.status === "running" && (
                    <Stack spacing={1}>
                      <Text fontSize="xs" color="blue.600">
                        {transcribeJob.model_name === AUTO_MODEL
                          ? "Choosing the best model (comparing on a sample page)…"
                          : "Transcribing in background…"}
                      </Text>
                      {transcribeJob.model_name && transcribeJob.model_name !== AUTO_MODEL && (
                        <Text fontSize="xs" color="gray.600">Model: {modelLabel(transcribeJob.model_name)}</Text>
                      )}
                      <DeviceStatusBadge />
                      <Progress.Root value={transcribeJob.total_images > 0 ? Math.round((transcribeJob.current_image / transcribeJob.total_images) * 100) : 0} maxW="220px">
                        <HStack gap="3">
                          <Progress.Track flex="1"><Progress.Range /></Progress.Track>
                          <Progress.ValueText>{transcribeJob.current_image}/{transcribeJob.total_images || "?"}</Progress.ValueText>
                        </HStack>
                      </Progress.Root>
                      {transcribeAvgSeconds != null && (
                        <Text fontSize="xs" color="gray.600">
                          ~{transcribeAvgSeconds.toFixed(1)}s/page avg (this session)
                          {transcribeEtaSeconds != null && ` · ETA ${formatDuration(transcribeEtaSeconds)}`}
                        </Text>
                      )}
                      <Button size="xs" variant="subtle" colorPalette="red" onClick={handleCancelBatchTranscribe}>
                        <FaStop /> Stop
                      </Button>
                    </Stack>
                  )}
                  {transcribeJob?.status === "pending" && (
                    <Text fontSize="xs" color="gray.500">Transcription queued…</Text>
                  )}
                  {transcribeJob?.status === "failed" && (
                    <Stack spacing={1}>
                      <Text fontSize="xs" color="red.600">Transcription error: {transcribeJob.error_message}</Text>
                      <Button size="xs" variant="subtle" onClick={() => setTranscribeDialogOpen(true)}>
                        <RiFileEditFill /> Retry
                      </Button>
                    </Stack>
                  )}
                  {transcribeJob?.status === "cancelled" && (
                    <Stack spacing={1}>
                      <Text fontSize="xs" color="orange.600">Stopped at {transcribeJob.current_image}/{transcribeJob.total_images || "?"}.</Text>
                      <Button size="xs" variant="subtle" onClick={() => setTranscribeDialogOpen(true)}>
                        <RiFileEditFill /> Resume
                      </Button>
                    </Stack>
                  )}
                  {transcribeJob?.status === "completed" && (
                    <Stack spacing={1}>
                      <Text fontSize="xs" color="green.600">✓ All {transcribeJob.total_images} pages transcribed.</Text>
                      <Button size="xs" variant="subtle" onClick={() => setTranscribeDialogOpen(true)}>
                        <RiFileEditFill /> Transcribe Again
                      </Button>
                    </Stack>
                  )}
                  <Dialog.Root placement="center">
                    <Dialog.Trigger asChild>
                      <Button
                        size="sm"
                        variant="subtle"
                        disabled={!projectId || !selectedImage || isUploading}
                      >
                        <RiFileEditFill /> Transcribe One
                      </Button>
                    </Dialog.Trigger>
                    <Portal>
                      <Dialog.Backdrop />
                      <Dialog.Positioner>
                        <Dialog.Content>
                          <Transcribe
                            images={images}
                            projectId={projectId}
                            selectedImageId={selectedImage?.id}
                            startPage={1}
                            onClose={handleTranscribeClose}
                          />
                          <Dialog.CloseTrigger top="0" insetEnd="-12" asChild>
                            <CloseButton bg="bg" size="sm" />
                          </Dialog.CloseTrigger>
                        </Dialog.Content>
                      </Dialog.Positioner>
                    </Portal>
                  </Dialog.Root>
                  <Button
                    size="sm"
                    variant="subtle"
                    onClick={() => navigate("/table/" + projectId)}
                  >
                    <FaDownload />
                    Edit in table
                  </Button>
                  <Button
                    size="sm"
                    variant="subtle"
                    colorPalette="red"
                    onClick={handleDeleteAll}
                    disabled={!projectId}
                  >
                    <FaRegTrashAlt /> Delete All Images
                  </Button>
                </Stack>
          )}
        </Tabs.Content>

        <Tabs.Content
          value="transcription"
          display="flex"
          flexDir="column"
          flex="1"
          minH={0}
        >
          <Stack flex="1" minH={0} display="flex" flexDir="column">
                <TranscriptionEditor
                  transcriptionText={transcriptionText}
                  setTranscriptionText={setTranscriptionText}
                  selectedImage={selectedImage}
                  handleTranscriptionUpdate={handleTranscriptionUpdate}
                />
                {selectedImage && (
                  <Stack spacing={1}>
                    <Text fontSize="xs" color={selectedImage.human_edited ? "blue.600" : "gray.500"}>
                      {selectedImage.human_edited
                        ? "✎ Manually edited — protected from automatic re-transcription"
                        : selectedImage.model_name
                        ? `Automatic transcription (${modelLabel(selectedImage.model_name)}) — not yet manually edited`
                        : "Not transcribed yet"}
                    </Text>
                    <HStack>
                      <Text fontSize="xs" color="gray.600">Diff vs. automatic:</Text>
                      <Button
                        size="xs"
                        variant="outline"
                        disabled={!canCompareWithAuto}
                        onClick={handleOpenAutoCompare}
                        title="Levenshtein distance between the automatic and human transcription — click to open the comparator"
                      >
                        {canCompareWithAuto ? autoDiffDistance : "—"}
                      </Button>
                      <Button
                        size="xs"
                        variant="subtle"
                        colorPalette="red"
                        disabled={!canCompareWithAuto}
                        onClick={handleOverwriteWithAuto}
                        title="Discard the human transcription and replace it with the automatic (model) result"
                      >
                        Overwrite with automatic
                      </Button>
                    </HStack>
                  </Stack>
                )}
                <Popover.Root
                  open={isAIAutoFixOpen}
                  onOpenChange={(e) => setIsAIAutoFixOpen(e.open)}
                >
                  <Popover.Trigger asChild>
                    <Button
                      size="sm"
                      variant="subtle"
                      disabled={!selectedImage}
                      onClick={() => setIsAIAutoFixOpen(true)}
                    >
                      <RiFileEditFill /> AI Auto Fix
                    </Button>
                  </Popover.Trigger>
                  <AIAutoFixModal
                    isOpen={isAIAutoFixOpen}
                    onClose={() => setIsAIAutoFixOpen(false)}
                    transcriptionText={transcriptionText}
                    selectedImage={selectedImage}
                    onSave={handleAIAutoFixSave}
                  />
                </Popover.Root>
          </Stack>
        </Tabs.Content>
      </Tabs.Root>
      {/* Background transcribe dialog */}
      <Dialog.Root
        open={transcribeDialogOpen}
        onOpenChange={(e) => setTranscribeDialogOpen(e.open)}
        placement="center"
        motionPreset="slide-in-bottom"
      >
        <Portal>
          <Dialog.Backdrop />
          <Dialog.Positioner>
            <Dialog.Content>
              <Dialog.Header>
                <Dialog.Title>Transcribe All Images</Dialog.Title>
                <Dialog.CloseTrigger asChild>
                  <CloseButton size="sm" />
                </Dialog.CloseTrigger>
              </Dialog.Header>
              <Dialog.Body>
                <Stack spacing={5}>
                  <Text fontSize="sm" color="gray.600">
                    Runs server-side for all {images.length} image(s). You can
                    close the browser — the job continues in the background.
                  </Text>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">Model</Text>
                    <ModelSelect
                      value={transcribeModel}
                      onChange={(m) => { markModelTouched(); setTranscribeModel(m); }}
                      quality={modelQuality}
                    />
                  </Stack>
                  <Stack spacing={2}>
                    <Text fontWeight="bold">Mode</Text>
                    <RadioGroup.Root
                      value={transcribeMode}
                      onValueChange={(d) => setTranscribeMode(d.value)}
                    >
                      <Stack spacing={2}>
                        <HStack>
                          <RadioGroup.Item value="skip">
                            <RadioGroup.ItemHiddenInput />
                            <RadioGroup.ItemIndicator />
                            <RadioGroup.ItemText>Skip already transcribed pages</RadioGroup.ItemText>
                          </RadioGroup.Item>
                        </HStack>
                        <HStack>
                          <RadioGroup.Item value="continue">
                            <RadioGroup.ItemHiddenInput />
                            <RadioGroup.ItemIndicator />
                            <RadioGroup.ItemText>Continue from first untranscribed page</RadioGroup.ItemText>
                          </RadioGroup.Item>
                        </HStack>
                        <HStack>
                          <RadioGroup.Item value="override">
                            <RadioGroup.ItemHiddenInput />
                            <RadioGroup.ItemIndicator />
                            <RadioGroup.ItemText>Override all (re-transcribe everything)</RadioGroup.ItemText>
                          </RadioGroup.Item>
                        </HStack>
                        <HStack>
                          <RadioGroup.Item value="range">
                            <RadioGroup.ItemHiddenInput />
                            <RadioGroup.ItemIndicator />
                            <RadioGroup.ItemText>Range (override only selected pages)</RadioGroup.ItemText>
                          </RadioGroup.Item>
                        </HStack>
                      </Stack>
                    </RadioGroup.Root>
                    {(transcribeMode === "override" || transcribeMode === "range") && (
                      <Text fontSize="xs" color="gray.500">
                        Pages a human has manually edited keep that edit — only the
                        automatic (model) copy is refreshed. Use "Overwrite with
                        automatic" on a page to replace a manual edit on purpose.
                      </Text>
                    )}
                  </Stack>
                  {transcribeMode === "range" && (
                    <HStack align="end" spacing={3}>
                      <Box flex="1">
                        <Text fontWeight="bold">From</Text>
                        <Input
                          type="number"
                          min={1}
                          max={images.length || 1}
                          value={transcribeRangeFrom}
                          onChange={(e) => setTranscribeRangeFrom(e.target.value)}
                        />
                      </Box>
                      <Box flex="1">
                        <Text fontWeight="bold">To</Text>
                        <Input
                          type="number"
                          min={1}
                          max={images.length || 1}
                          value={transcribeRangeTo}
                          onChange={(e) => setTranscribeRangeTo(e.target.value)}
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
                            <Checkbox.Label>Ignore short lines near borders (margin notes/noise)</Checkbox.Label>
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
                <Button variant="outline" onClick={() => setTranscribeDialogOpen(false)}>Cancel</Button>
                <Button
                  colorPalette="purple"
                  loading={transcribeStarting}
                  onClick={handleStartBatchTranscribe}
                >
                  Start Transcription
                </Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>
      {/* IIIF conflict dialog */}
      <Dialog.Root
        open={iiifConflict}
        onOpenChange={(e) => setIiifConflict(e.open)}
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
                <Text>This project already has downloaded images. What would you like to do?</Text>
              </Dialog.Body>
              <Dialog.Footer gap={2}>
                <Button variant="outline" onClick={() => setIiifConflict(false)}>Cancel</Button>
                <Button variant="outline" onClick={() => { setIiifConflict(false); handleServerIiifDownload("append"); }}>
                  Append after existing
                </Button>
                <Button colorPalette="red" onClick={() => { setIiifConflict(false); handleServerIiifDownload("restart"); }}>
                  Restart from page 1
                </Button>
              </Dialog.Footer>
            </Dialog.Content>
          </Dialog.Positioner>
        </Portal>
      </Dialog.Root>
      <LayoutAnalysisDialog
        open={layoutOpen}
        onClose={() => setLayoutOpen(false)}
        image={selectedImage}
        refreshKey={layoutRefresh}
        onOpenPhotogrammetry={() => setPhotoOpen(true)}
        onScaleSaved={handleScaleSaved}
      />
      {project && (
        <ModelEvaluationDialog
          open={modelEvalOpen}
          onClose={() => setModelEvalOpen(false)}
          projects={[{ id: project.id ?? Number(projectId), name: project.name, image_count: images.length }]}
          selectedImageId={selectedImage?.id ?? null}
          onChanged={async () => {
            try {
              setProject(await fetchProject(projectId));
            } catch { /* keep the old data */ }
          }}
        />
      )}
      <ManuscriptLayoutDialog
        open={manuscriptLayoutOpen}
        onClose={() => setManuscriptLayoutOpen(false)}
        project={project ? { id: project.id ?? Number(projectId), name: project.name } : null}
        onOpenPage={(imageId) => {
          const img = images.find((i) => i.id === imageId);
          if (!img) return;
          setMainImage(img.original);
          setManuscriptLayoutOpen(false);
          setLayoutOpen(true);
        }}
      />
      <PhotogrammetryDialog
        open={photoOpen}
        onClose={() => setPhotoOpen(false)}
        image={selectedImage}
        onSaved={handleScaleSaved}
      />
      {isIiifDownloaderOpen && (
        <IiifDownloader
          iiifUrl={project.iiif_url}
          projectId={projectId}
          startPage={images.length + 1}
          open={isIiifDownloaderOpen}
          onOpenChange={(e) => setIsIiifDownloaderOpen(e.open)}
          onClose={handleIiifDownloaderClose}
        />
      )}
    </Box>
  );
};

export default Sidebar;
