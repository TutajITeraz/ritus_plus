import { useMemo } from "react";
import { HStack, Portal, Select, Text } from "@chakra-ui/react";
import { useModelItems } from "../utils/modelList";
import { useModelCollection } from "../utils/claudeAvailability";
import { bestModel, formatQuality } from "../utils/modelQuality";

/**
 * Model dropdown shared by every transcription dialog. Next to each model it
 * shows, in small grey text, its quality on this manuscript (or the mean over
 * the chosen manuscripts) from the automatic model selection.
 *
 * Props:
 *   value, onChange(model)
 *   quality      – {model: percent}; models without a value show nothing
 *   qualityHint  – optional {model: string} shown instead of the bare percent
 *   extraItems   – items put before the models (e.g. the "auto" option)
 *   container    – portal container ref (dialogs that need it)
 *   includeClaude – false hides the Claude models
 */
const ModelSelect = ({
  value,
  onChange,
  quality = null,
  qualityHint = null,
  extraItems = [],
  container = null,
  disabled = false,
  size = "md",
  label = null,
  includeClaude = true,
}) => {
  const modelItems = useModelItems();
  const items = useMemo(
    () => [
      ...extraItems,
      ...modelItems.filter((m) => includeClaude || !m.value.startsWith("claude-")),
    ],
    [extraItems, includeClaude, modelItems]
  );
  const collection = useModelCollection(items);
  const best = bestModel(quality)?.model;

  const content = (
    <Select.Positioner>
      <Select.Content>
        {collection.items.map((item) => {
          const q = quality?.[item.value];
          const hint = qualityHint?.[item.value] ?? formatQuality(q);
          return (
            <Select.Item item={item} key={item.value}>
              <HStack justify="space-between" w="full" gap={3}>
                <Text>{item.label}</Text>
                {(hint || item.description) && (
                  <Text fontSize="xs" color="gray.500" whiteSpace="nowrap">
                    {item.description || hint}
                    {item.value === best && " · best"}
                  </Text>
                )}
              </HStack>
              <Select.ItemIndicator />
            </Select.Item>
          );
        })}
      </Select.Content>
    </Select.Positioner>
  );

  return (
    <Select.Root
      collection={collection}
      value={[value]}
      onValueChange={(d) => d.value[0] && onChange(d.value[0])}
      disabled={disabled}
      size={size}
    >
      <Select.HiddenSelect />
      {label && <Select.Label>{label}</Select.Label>}
      <Select.Control>
        <Select.Trigger>
          <Select.ValueText placeholder="Select model" />
        </Select.Trigger>
        <Select.IndicatorGroup>
          {quality?.[value] != null && (
            <Text fontSize="xs" color="gray.500" mr={1}>
              {formatQuality(quality[value])}
            </Text>
          )}
          <Select.Indicator />
        </Select.IndicatorGroup>
      </Select.Control>
      {container ? <Portal container={container}>{content}</Portal> : content}
    </Select.Root>
  );
};

export default ModelSelect;
