import { calculateLevenshteinSimilarity } from "../utils/lookup";

const isInteger = (value) => {
  if (value === "" || value == null) return true;
  return Number.isInteger(Number(value));
};

const validateSelectOrList = (value) => {
  if (value == null || value === "") return null;
  // Validation is handled elsewhere using dictionaries
  return null;
};

const ContentStructure = [
  {
    name: "id",
    display_name: "ID",
    type: "number",
    editable: true,
    can_be_null: true,
    validationFunction: (value, _row, index) =>
      value == null || value === ""
        ? null
        : isInteger(value)
        ? null
        : `Invalid integer at row ${index + 1}`,
  },
  {
    name: "manuscript_id",
    display_name: "Manuscript ID",
    type: "number",
    editable: true,
    can_be_null: true,
    validationFunction: (value) =>
      value == null || value === ""
        ? null
        : isNaN(value)
        ? "Must be a number"
        : null,
  },
  {
    name: "formula_id",
    display_name: "Formula ID",
    type: "number",
    editable: true,
    can_be_null: true,
    
    dictionary_key_col: "id",
    dictionary_display_col: "id",
    dictionary_export_col: "id",

    validationFunction: (value) =>
      value == null || value === ""
        ? null
        : isNaN(value)
        ? "Must be a number"
        : null,
    dictionary: "formulas.csv",
    lookupColumn: "formula_text_from_ms",
  },
  {
    name: "formula_text_from_ms",
    display_name: "Formula Text from MS",
    type: "text",
    editable: true,
    can_be_null: true,
    width: 300,
    style: {
      whiteSpace: "normal",
      wordWrap: "break-word",
    },
  },
  {
    name: "formula_standardized",
    display_name: "Formula Standardized",
    type: "automatic",
    editable: false,
    can_be_null: true,
    parentColumn: "formula_id",
    dictionary: "formulas.csv",
    dictionary_key_col: "id",
    dictionary_display_col: "text",
    dictionary_export_col: "text",
    width: 300,
    style: {
      whiteSpace: "normal",
      wordWrap: "break-word",
    },
  },
  {
    name: "levenshtein",
    display_name: "Levenshtein similarity",
    type: "text",
    editable: false,
    can_be_null: true,
    computeFunction: (content) => {
      // Compared case-insensitively: the standardized text capitalises proper
      // nouns and sentence openings ("Deus", "Qui vivis") that the manuscript
      // transcription writes in lower case. Those are not textual differences,
      // and counting them kept an otherwise identical pair off 100%.
      const text1 = (content.formula_text_from_ms || "").trim();
      const rawStandardized = (content.formula_standardized || "").trim();
      // "N/A" is what an automatic column shows when no formula is linked, so
      // there is nothing to compare against - report no similarity rather than
      // the edit distance to the literal letters "N/A".
      const text2 = rawStandardized === "N/A" ? "" : rawStandardized;
      if (!text1 || !text2) return "";
      // Runs of whitespace are collapsed for the same reason: the split rejoins
      // a prayer's tokens with single spaces, while the reference text may keep
      // the double space the edition prints between sentences. That is layout,
      // not a difference in wording.
      const fold = (t) => t.replace(/\s+/g, " ").toLowerCase();
      const a = fold(text1);
      const b = fold(text2);
      const matches = calculateLevenshteinSimilarity(
        [{ id: "1", text: b }],
        a,
        new Map()
      );
      if (!matches.length) return "";
      const distance = matches[0].levenstein;
      const maxLength = Math.max(a.length, b.length);
      const similarity = maxLength
        ? ((maxLength - distance) / maxLength) * 100
        : 0;
      return `${similarity.toFixed(2)}%`;
    },
  },
  {
    name: "similarity_by_user",
    display_name: "Similarity by User",
    value: "",
    can_be_null: true,
    type: "select",
    display_element: (value) => {
      const options = ["", "0", "0.5", "1"];
      return options.includes(value) ? value : "";
    },
  },
  {
    name: "sequence_in_ms",
    display_name: "Sequence in MS",
    type: "sequence",
    editable: true,
    can_be_null: false,
    validationFunction: (value) => {
      if (value == null || value === "") return "Must not be empty";
      if (isNaN(value) || !Number.isInteger(Number(value)))
        return "Must be an integer";
      return null;
    },
  },
  {
    name: "where_in_ms_from",
    display_name: "Where in MS From",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "where_in_ms_to",
    display_name: "Where in MS To",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "digital_page_number",
    display_name: "Digital Page Number",
    type: "number",
    editable: true,
    can_be_null: true,
    value: "",
  },
  {
    name: "rite_name_from_ms",
    display_name: "Rubric Name from MS",
    value: "",
    can_be_null: true,
    type: "text",
    width: 200,
  },
  {
    name: "subrite_name_from_ms",
    display_name: "Subrubric Name from MS",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "rite_id",
    display_name: "Rubric ID",
    type: "number",
    editable: true,
    can_be_null: true,
    validationFunction: (value) =>
      value == null || value === ""
        ? null
        : isNaN(value)
        ? "Must be a number"
        : null,
    dictionary: "rite_names.csv",
    lookupColumn: "rite_name_from_ms",
    dictionary_key_col: "id",
    dictionary_display_col: "id",
    dictionary_export_col: "id",
  },
  {
    name: "rite_name_standarized",
    display_name: "Rubric Name Standarized",
    type: "automatic",
    editable: false,
    can_be_null: true,
    parentColumn: "rite_id",
    dictionary: "rite_names.csv",
    dictionary_key_col: "id",
    dictionary_display_col: "text",
    dictionary_export_col: "text",
    validationFunction: (value, _row, index) =>
      value == null || value === ""
        ? null
        : isInteger(value)
        ? null
        : `Invalid integer at row ${index + 1}`,
  },
  {
    name: "rite_sequence_in_the_MS",
    display_name: "Rubric Sequence in MS",
    value: "",
    can_be_null: true,
    type: "number",
    validationFunction: (value, _row, index) =>
      value == null || value === ""
        ? null
        : isInteger(value)
        ? null
        : `Invalid integer at row ${index + 1}`,
  },
  {
    name: "original_or_added",
    display_name: "Original or Added",
    value: "",
    can_be_null: true,
    type: "select",
    display_element: (value) => {
      const options = ["", "ORIGINAL", "ADDED"];
      return options.includes(value) ? value : "";
    },
  },
  {
    name: "biblical_reference",
    display_name: "Biblical Reference",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "reference_to_other_items",
    display_name: "Reference to Other Items",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "edition_index",
    display_name: "Edition Index",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "edition_subindex",
    display_name: "Edition Subindex",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "comments",
    display_name: "Comments",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "function_id",
    display_name: "Function ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "functions.csv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    },
  },
  {
    name: "subfunction_id",
    display_name: "Subfunction ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "functions.csv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    },
  },
  {
    name: "liturgical_genre_id",
    display_name: "Liturgical Genre ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "liturgical_genres.tsv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    }
    },
  {
    name: "music_notation_id",
    display_name: "Music Notation ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "music_notation.tsv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    }
  },
  {
    name: "quire_id",
    display_name: "Quire ID",
    value: "",
    can_be_null: true,
    type: "number",
    validationFunction: (value, _row, index) =>
      value == null || value === ""
        ? null
        : isInteger(value)
        ? null
        : `Invalid integer at row ${index + 1}`,
  },
  {
    name: "section_id",
    display_name: "Section ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "sections.tsv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    }
  },
  {
    name: "subsection_id",
    display_name: "Subsection ID",
    value: "",
    can_be_null: true,
    type: "select",
    dictionary: "sections.tsv",
    validationFunction: (value) => {
      if (value == null || value === "") return null;
      // Validation is handled in validateRow using dictionaries
      return null;
    }
  },
  {
    name: "contributor_id",
    display_name: "Contributor ID",
    value: "",
    can_be_null: true,
    type: "text",
  },
  {
    name: "entry_date",
    display_name: "Entry Date",
    value: "",
    can_be_null: true,
    type: "text",
  },


  // --- New fields from Content model ---
  // (digital_page_number is one of these too; it sits next to the Where in MS
  // columns because that is the folio it belongs to.)
  {
    name: "proper_texts",
    display_name: "Proper Texts",
    type: "boolean",
    editable: true,
    can_be_null: true,
    value: "",
  },
  {
    name: "layer",
    display_name: "Layer",
    type: "select",
    dictionary: "layer.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "mass_hour",
    display_name: "Mass/Hour",
    type: "select",
    dictionary: "mass_hour.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "genre",
    display_name: "Genre",
    type: "select",
    dictionary: "genre.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "season_month",
    display_name: "Season/Month",
    type: "select",
    dictionary: "season_month.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "week",
    display_name: "Week",
    type: "select",
    dictionary: "week.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "day",
    display_name: "Day",
    type: "select",
    dictionary: "day.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  // --- Fields for chants (filled by the Cantus Index conversion) ---
  // Sent to eCatalogus as Content.cantus_id, chant_mode_id (by short name),
  // chant_differentia_id (Differentiae Database ID, by short name) and melody
  // (Volpiano). chant_mode.tsv is kept current by ecatalogus_dicts.py sync;
  // the differentiae stay text, see SYNCABLE there.
  {
    name: "cantus_id",
    display_name: "Cantus ID",
    type: "text",
    editable: true,
    can_be_null: true,
    value: "",
    dictionary: "cantus_ids.csv",
    dictionary_key_col: "id",
    dictionary_display_col: "id",
    dictionary_export_col: "id",
    lookupColumn: "formula_text_from_ms",
  },
  {
    name: "cantus_preview",
    display_name: "Cantus Preview",
    type: "automatic",
    editable: false,
    can_be_null: true,
    parentColumn: "cantus_id",
    dictionary: "cantus_ids.csv",
    dictionary_key_col: "id",
    dictionary_display_col: "text",
    dictionary_export_col: "text",
    width: 300,
    style: {
      whiteSpace: "normal",
      wordWrap: "break-word",
    },
  },
  {
    name: "chant_mode",
    display_name: "Chant Mode",
    type: "select",
    dictionary: "chant_mode.tsv",
    dictionary_key_col: "short_name",
    dictionary_display_col: "name",
    dictionary_export_col: "short_name",
    editable: true,
    can_be_null: true,
    validationFunction: validateSelectOrList,
  },
  {
    name: "chant_differentia",
    display_name: "Chant Differentia",
    type: "text",
    editable: true,
    can_be_null: true,
    value: "",
  },
  {
    name: "melody",
    display_name: "Melody",
    type: "text",
    editable: true,
    can_be_null: true,
    value: "",
    width: 300,
    style: {
      whiteSpace: "normal",
      wordWrap: "break-word",
    },
  },
  {
    name: 'text_standarization__usu_id',
    display_name: 'USU id',
    type: 'text',
    editable: true,
    can_be_null: true
  }

];

export default ContentStructure;
