import PropTypes from "prop-types";
import { Box, Stack, Text } from "@chakra-ui/react";
import { modelLabel } from "../utils/modelLabels";
import { formatUsd } from "../utils/modelQuality";

/**
 * What a model comparison will cost in Claude credit, from the server's
 * estimate (/api/model-evaluation/estimate): per-page cost from the key's own
 * usage log (or a typical figure), times the Claude calls needed. Compared
 * with the remaining credit when the key's owner entered a balance.
 */
const CostEstimate = ({ estimate, error, title = "Estimated Claude cost" }) => {
  if (error) return <Text fontSize="xs" color="red.600">Cost estimate unavailable: {error}</Text>;
  if (!estimate) return <Text fontSize="xs" color="gray.500">Estimating the cost…</Text>;

  const remaining = estimate.credit?.estimated_remaining_usd;
  const enough = estimate.sufficient;
  const perPage = Object.entries(estimate.per_page || {})
    .map(([m, p]) =>
      `${modelLabel(m)} ≈ ${formatUsd(p.usd)}/page${p.basis_calls ? ` (mean of your last ${p.basis_calls})` : " (typical)"}`)
    .join(" · ");

  return (
    <Box borderWidth="1px" borderRadius="md" p={3} bg={enough === false ? "red.50" : "gray.50"} _dark={{ bg: enough === false ? "red.950" : "gray.900" }}>
      <Stack gap={1}>
        <Text fontWeight="bold" fontSize="sm">
          {title}: {estimate.claude_calls ? `≈ ${formatUsd(estimate.total_usd)}` : "$0 (no Claude calls needed)"}
        </Text>
        <Text fontSize="xs" color="gray.600">
          {estimate.evaluations} manuscript(s) to compare
          {estimate.already_evaluated ? `, ${estimate.already_evaluated} already compared (their best model is used)` : ""}
          {estimate.no_pages ? `, ${estimate.no_pages} without pages` : ""}
          {estimate.fragment_calls ? `, ${estimate.fragment_calls} fragment page(s) transcribed by the reference model` : ""}
          {" · "}Claude calls: {estimate.claude_calls} ({estimate.reference_calls} reference
          {estimate.evaluations - estimate.reference_calls > 0
            ? `, ${estimate.evaluations - estimate.reference_calls} reused`
            : ""}
          ) · local model runs: {estimate.local_runs}
        </Text>
        {estimate.claude_calls > 0 && <Text fontSize="xs" color="gray.500">{perPage}</Text>}
        {estimate.claude_calls > 0 && (
          remaining != null ? (
            <Text fontSize="xs" color={enough ? "green.700" : "red.600"} fontWeight="medium">
              Estimated credit left on the key: {formatUsd(remaining)} —{" "}
              {enough ? "enough for this run" : "NOT enough for this run; top up in the Anthropic Console"}
            </Text>
          ) : estimate.key_available ? (
            <Text fontSize="xs" color="gray.500">
              Credit balance unknown - enter it in Settings to have it checked here.
            </Text>
          ) : (
            <Text fontSize="xs" color="red.600">No Claude API key available.</Text>
          )
        )}
      </Stack>
    </Box>
  );
};

CostEstimate.propTypes = {
  estimate: PropTypes.object,
  error: PropTypes.string,
  title: PropTypes.string,
};

export default CostEstimate;
