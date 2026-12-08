import {
  Dialog,
  Portal,
  CloseButton,
  Box,
  Flex,
  Stack,
  HStack,
  Text,
  Button,
  Spinner,
  Table,
  Badge,
  Progress,
  Wrap,
} from "@chakra-ui/react";
import { useCallback, useEffect, useState } from "react";
import PropTypes from "prop-types";
import {
  fetchLayoutSummary,
  startManuscriptLayout,
  cancelManuscriptLayout,
  regroupManuscriptLayout,
  downloadServerFile,
} from "../apiUtils";
import { toaster } from "@/components/ui/toaster";
import LayoutSchematic from "./LayoutSchematic";
import { CODICOLOGICAL_COLUMNS, safeName } from "../utils/layoutFormat";

const ACTIVE = ["pending", "running"];

// The layout of a whole manuscript: every page analysed (no AI), the pages
// grouped into layout types A, B, ... and described in one table, as in
// eCatalogus (Data_landense.png). The analysis runs in a server queue; the
// table is computed on the server from the stored page analyses, with the
// scales the pages have now - photogrammetry done later shows up at once.
const ManuscriptLayoutDialog = ({ open, onClose, project, onOpenPage }) => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [acting, setActing] = useState("");

  const load = useCallback(async () => {
    if (!project) return null;
    const d = await fetchLayoutSummary(project.id);
    setData(d);
    return d;
  }, [project]);

  useEffect(() => {
    if (!open || !project) return;
    setLoading(true);
    load()
      .catch((e) => toaster.create({ title: "Manuscript layout", description: e.message, type: "error" }))
      .finally(() => setLoading(false));
  }, [open, project, load]);

  // follow the job while it is queued / running
  const running = ACTIVE.includes(data?.job?.status);
  useEffect(() => {
    if (!open || !running) return;
    const t = setInterval(() => {
      load()
        .then((d) => {
          if (d && !ACTIVE.includes(d.job?.status) && d.job?.status === "completed") {
            toaster.create({
              title: "Manuscript layout ready",
              description: `${d.groups.length} layout type(s) on ${d.analyzed} page(s).`,
              type: "success",
              duration: 5000,
            });
          }
        })
        .catch(() => {});
    }, 2000);
    return () => clearInterval(t);
  }, [open, running, load]);

  const act = async (name, fn) => {
    setActing(name);
    try {
      const d = await fn();
      if (d && d.rows !== undefined) setData(d);
    } catch (e) {
      toaster.create({ title: "Manuscript layout", description: e.message, type: "error" });
    } finally {
      setActing("");
    }
  };

  const start = (force) => {
    if (force && !window.confirm("Analyse every page again, also pages that already have a current analysis?")) return;
    act(force ? "force" : "start", () => startManuscriptLayout(project.id, force));
  };

  const downloadZip = () =>
    act("zip", () => downloadServerFile(`/api/projects/${project.id}/layout-summary/export.zip`, `Layout_${safeName(project.name)}.zip`));

  const downloadPng = (g) =>
    act(`png${g.letter}`, () => downloadServerFile(`/api/projects/${project.id}/layout-summary/schematic/${g.letter}.png`, g.filename));

  const job = data?.job;
  const hasSummary = (data?.groups || []).length > 0;
  const pct = job?.total ? Math.round((100 * (job.done || 0)) / job.total) : 0;

  return (
    <Dialog.Root open={open} onOpenChange={(e) => !e.open && onClose()} size="cover" placement="center">
      <Portal>
        <Dialog.Backdrop />
        <Dialog.Positioner>
          <Dialog.Content>
            <Dialog.Header>
              <HStack justify="space-between" w="100%" pr={10} wrap="wrap" gap={3}>
                <Dialog.Title>Manuscript layout{project ? ` — ${project.name}` : ""}</Dialog.Title>
                <HStack gap={2} wrap="wrap">
                  {running ? (
                    <Button size="sm" colorPalette="red" variant="subtle" loading={acting === "cancel"}
                      onClick={() => act("cancel", () => cancelManuscriptLayout(project.id))}>
                      Stop
                    </Button>
                  ) : (
                    <>
                      <Button size="sm" colorPalette="blue" loading={acting === "start"} onClick={() => start(false)}
                        title="Analyse the pages without a current analysis (pages analysed by a transcription are reused), then group all pages">
                        {hasSummary ? "Update analysis" : "Analyze manuscript"}
                      </Button>
                      <Button size="sm" variant="outline" loading={acting === "force"} onClick={() => start(true)}>
                        Re-analyze all pages
                      </Button>
                    </>
                  )}
                  {data?.stale && !running && (
                    <Button size="sm" variant="outline" colorPalette="orange" loading={acting === "regroup"}
                      onClick={() => act("regroup", () => regroupManuscriptLayout(project.id))}
                      title="Pages were analysed after the grouping: group them again (no new analysis)">
                      Update grouping
                    </Button>
                  )}
                  <Button size="sm" variant="subtle" colorPalette="green" disabled={!hasSummary} loading={acting === "zip"} onClick={downloadZip}>
                    Download CSV + diagrams (ZIP)
                  </Button>
                </HStack>
              </HStack>
            </Dialog.Header>
            <Dialog.Body overflowY="auto">
              {loading && !data ? (
                <Flex h="50vh" align="center" justify="center" gap={3}>
                  <Spinner /> <Text>Loading…</Text>
                </Flex>
              ) : !data ? null : (
                <Stack gap={5}>
                  <Stack gap={1}>
                    <HStack gap={3} wrap="wrap">
                      <Text fontSize="sm">
                        {data.analyzed} of {data.pages} page(s) analysed
                        {data.current < data.analyzed ? ` (${data.analyzed - data.current} with an older algorithm)` : ""}
                      </Text>
                      {data.summary_at && (
                        <Text fontSize="xs" color="gray.500">
                          grouped {new Date(data.summary_at + "Z").toLocaleString()}
                        </Text>
                      )}
                      {job && (
                        <Badge colorPalette={job.status === "failed" ? "red" : running ? "blue" : "gray"}>
                          {job.status === "pending" ? "queued" : job.status}
                          {job.failed_pages ? ` · ${job.failed_pages} page(s) failed` : ""}
                        </Badge>
                      )}
                    </HStack>
                    {running && (
                      <Box maxW="480px">
                        <Progress.Root value={job.status === "pending" ? null : pct} size="sm">
                          <Progress.Track><Progress.Range /></Progress.Track>
                        </Progress.Root>
                        <Text fontSize="xs" color="gray.600" mt={1}>
                          {job.status === "pending"
                            ? "Waiting in the queue (other manuscripts first)…"
                            : `Page ${job.done} of ${job.total}…`}
                        </Text>
                      </Box>
                    )}
                    {job?.error && <Text fontSize="xs" color="red.600">{job.error}</Text>}
                    {data.stale && !running && (
                      <Text fontSize="xs" color="orange.600">
                        Some pages were analysed (for instance by a transcription) after the grouping - use
                        &quot;Update grouping&quot;.
                      </Text>
                    )}
                    {!hasSummary && !running && (
                      <Text fontSize="sm" color="gray.600">
                        Analyse the manuscript to group its pages into layout types. Pages already analysed (for
                        example during transcription) are not analysed again.
                      </Text>
                    )}
                  </Stack>

                  {hasSummary && (
                    <>
                      <Stack gap={2}>
                        <Text fontWeight="bold">Layout</Text>
                        <Box overflowX="auto">
                          <Table.Root size="sm" variant="outline" striped>
                            <Table.Header>
                              <Table.Row>
                                {CODICOLOGICAL_COLUMNS.map(([k, label]) => (
                                  <Table.ColumnHeader key={k} whiteSpace="normal" minW={k === "comments" ? "220px" : undefined}>
                                    {label}
                                  </Table.ColumnHeader>
                                ))}
                                <Table.ColumnHeader>pages</Table.ColumnHeader>
                                <Table.ColumnHeader whiteSpace="normal">marginal notes</Table.ColumnHeader>
                              </Table.Row>
                            </Table.Header>
                            <Table.Body>
                              {data.rows.map((r, i) => (
                                <Table.Row key={i}>
                                  {CODICOLOGICAL_COLUMNS.map(([k]) => (
                                    <Table.Cell key={k} fontWeight={k === "where" ? "semibold" : undefined} whiteSpace={k === "comments" ? "normal" : "nowrap"}>
                                      {r[k] || "–"}
                                    </Table.Cell>
                                  ))}
                                  <Table.Cell>{r.run_pages}</Table.Cell>
                                  <Table.Cell whiteSpace="normal">{r.marginalia || "–"}</Table.Cell>
                                </Table.Row>
                              ))}
                            </Table.Body>
                          </Table.Root>
                        </Box>
                        {data.skipped?.length > 0 && (
                          <Text fontSize="xs" color="gray.500">
                            Without text (not grouped): {data.skipped.join(", ")}
                          </Text>
                        )}
                      </Stack>

                      <Stack gap={2}>
                        <Text fontWeight="bold">Layout types</Text>
                        <Wrap gap={4}>
                          {data.groups.map((g) => (
                            <Stack key={g.letter} borderWidth="1px" borderRadius="md" p={3} gap={2} align="center" w="230px">
                              <HStack justify="space-between" w="100%">
                                <Text fontWeight="bold" fontSize="lg">{g.letter}</Text>
                                <Badge>{g.image_ids.length} page(s)</Badge>
                              </HStack>
                              <Flex h="220px" align="center" justify="center">
                                <LayoutSchematic geometry={g.schematic} height={220} maxWidth={200} title={g.filename} />
                              </Flex>
                              <Text fontSize="xs" color="gray.600" textAlign="center">
                                {g.row?.columns} col. · {g.row?.lines} lines · {g.row?.written}
                              </Text>
                              <Text fontSize="xs" color="gray.500" textAlign="center" lineClamp={2} title={g.pages.join(", ")}>
                                e.g.{" "}
                                {onOpenPage ? (
                                  <Button variant="plain" size="xs" p={0} h="auto" color="blue.600"
                                    onClick={() => onOpenPage(g.representative)}>
                                    {g.representative_name}
                                  </Button>
                                ) : (
                                  g.representative_name
                                )}
                              </Text>
                              <Button size="xs" variant="outline" w="100%" loading={acting === `png${g.letter}`} onClick={() => downloadPng(g)}>
                                {g.filename}
                              </Button>
                            </Stack>
                          ))}
                        </Wrap>
                      </Stack>
                    </>
                  )}
                </Stack>
              )}
            </Dialog.Body>
            <Dialog.CloseTrigger asChild>
              <CloseButton size="sm" />
            </Dialog.CloseTrigger>
          </Dialog.Content>
        </Dialog.Positioner>
      </Portal>
    </Dialog.Root>
  );
};

ManuscriptLayoutDialog.propTypes = {
  open: PropTypes.bool,
  onClose: PropTypes.func.isRequired,
  project: PropTypes.shape({ id: PropTypes.number, name: PropTypes.string }),
  onOpenPage: PropTypes.func,
};

export default ManuscriptLayoutDialog;
