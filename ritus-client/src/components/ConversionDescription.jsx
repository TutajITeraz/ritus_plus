export const ContentStructure_conv = {
  id: {
    UsuariumStructure: "id_usu",
  },
  rism_id: {
    UsuariumStructure: "SOURCE",
    mappingFunction: (row) => {
      const value = row.rism_id;
      return value ? `RISM:${value}` : "";
    },
    reverseMappingFunction: (row) => {
      const value = row.SOURCE;
      return value ? value.replace("RISM:", "") : "";
    },
  },
  text_standarization__usu_id: {
    UsuariumStructure: "STANDARD ITEM",
    mappingFunction: (row) => {
      const value = row.text_standarization__usu_id;
      if (!value || typeof value !== "string") {
        console.warn(`Invalid value for text_standarization__usu_id:`, {
          value,
          type: typeof value,
          stringified: JSON.stringify(value),
        });
        return "";
      }
      const match = value.match(/\((\w+)\)/);
      return match ? match[1] : "";
    },
    reverseMappingFunction: () => "", // No reverse conversion
  },
  formula_text_from_ms: {
    UsuariumStructure: "ITEM",
    CantusStructure: "field_full_text",
  },
  digital_page_number: {
    UsuariumStructure: "PAGE NUMBER (DIGITAL)",
    CantusStructure: "field_imageref_from_chant",
  },
  where_in_ms_from: {
    UsuariumStructure: "PAGE NUMBER (ORIGINAL)",
    byTarget: { CantusStructure: { to: "field_folio" } },
    mappingFunction: (row) =>
      row.where_in_ms_to
        ? `${row.where_in_ms_from || ""} - ${row.where_in_ms_to || ""}`
        : row.where_in_ms_from || "",
    reverseMappingFunction: (row) => {
      const value = row["PAGE NUMBER (ORIGINAL)"];
      if (!value) return { where_in_ms_from: "", where_in_ms_to: "" };
      const [from, to] = value.split(" - ").map((s) => s.trim());
      return { where_in_ms_from: from || "", where_in_ms_to: to || "" };
    },
  },
  where_in_ms_to: {
    // Handled by where_in_ms_from mapping
  },
  genre: {
    UsuariumStructure: "GENRE",
  },
  function_id: {
    UsuariumStructure: "GENRE",
    mappingFile: "/data/mapping/function_id_to_genre.tsv",
    // The canonical Cantus genre of the function (first of its cantus_codes).
    byTarget: {
      CantusStructure: { to: "field_genre", mappingFile: "/data/mapping/function_id_to_cantus_genre.tsv" },
    },
  },
  subfunction_id: {
    UsuariumStructure: "GENRE",
    mappingFile: "/data/mapping/subfunction_id_to_genre.tsv",
  },
  // Every Mass/Hour has a Cantus Service (Cantus is coarser: N1-N3 -> M,
  // M1-M3 -> MASS, I+ -> P); the reverse of CantusStructure_conv.field_office.
  // Codes kept in comments ("Cantus office: E") do not come back.
  mass_hour: {
    CantusStructure: "field_office",
    mappingFile: "/data/mapping/mass_hour_to_cantus_office.tsv",
  },
  // --- eCatalogus (Content) -> Cantus Index: the reverse of CantusStructure_conv.
  // What Content cannot carry is not restored: field_position, field_finalis,
  // the old field_differentia, field_full_text_original, field_melody_id, the
  // kind of marginalia (L/R/T/B/P all became ADDED, back as A), modes outside
  // the Cantus description, and the per-folio numbers of field_sequence (they
  // are renumbered 1..n on each folio).
  subrite_name_from_ms: {
    CantusStructure: "field_rubrics",
  },
  // Codes of Cantus Services that are not a Mass/Hour travel in the comments
  // as "Cantus office: E" (see CantusStructure_conv.field_notes_chant); take
  // them out of the notes and put them back into field_office.
  comments: {
    byTarget: {
      CantusStructure: {
        mappingFunction: (row) => {
          const comments = String(row.comments ?? "");
          const match = comments.match(/(?:^|; )Cantus office: ([^;]+)$/);
          if (!match) return { field_notes_chant: comments };
          // A Mass/Hour set in the row wins over the remembered Cantus code.
          return {
            field_notes_chant: comments.slice(0, match.index),
            ...(row.mass_hour ? {} : { field_office: match[1].trim() }),
          };
        },
      },
    },
  },
  cantus_id: {
    CantusStructure: "field_cantus_id",
  },
  original_or_added: {
    byTarget: {
      CantusStructure: {
        to: "field_marginalia",
        mappingFunction: (row) => (String(row.original_or_added ?? "").toUpperCase() === "ADDED" ? "A" : ""),
      },
    },
  },
  // Rite name -> the canonical Cantus feast of that rite; rites that came
  // from elsewhere than Cantus have none and leave the feast empty.
  rite_id: {
    CantusStructure: "field_feast",
    mappingFile: "/data/mapping/rite_id_to_cantus_feast.tsv",
  },
  chant_mode: {
    CantusStructure: "field_mode",
  },
  chant_differentia: {
    CantusStructure: "field_differentia_database",
  },
  melody: {
    CantusStructure: "field_melody",
  },
};

export const UsuariumStructure_conv = {
  id_usu: {
    ContentStructure: "id",
  },
  SOURCE: {
    ContentStructure: "rism_id",
    mappingFunction: (row) => {
      const value = row.SOURCE;
      return value ? value.replace("RISM:", "") : "";
    },
    reverseMappingFunction: (row) => {
      const value = row.rism_id;
      return value ? `RISM:${value}` : "";
    },
  },
  "STANDARD ITEM": {
    ContentStructure: "text_standarization__usu_id",
    mappingFunction: () => "", // No forward conversion
    reverseMappingFunction: (row) => {
      const value = row["STANDARD ITEM"];
      if (!value || typeof value !== "string") {
        console.warn(`Invalid value for STANDARD ITEM:`, {
          value,
          type: typeof value,
          stringified: JSON.stringify(value),
        });
        return "";
      }
      const match = value.match(/\((\w+)\)/);
      return match ? match[1] : "";
    },
  },
  ITEM: {
    ContentStructure: "formula_text_from_ms",
  },
  "PAGE NUMBER (DIGITAL)": {
    ContentStructure: "digital_page_number",
  },
  "PAGE NUMBER (ORIGINAL)": {
    ContentStructure: ["where_in_ms_from", "where_in_ms_to"],
    mappingFunction: (row) => {
      const value = row["PAGE NUMBER (ORIGINAL)"];
      if (!value) return { where_in_ms_from: "", where_in_ms_to: "" };
      const [from, to] = value.split("-").map((s) => s.trim());
      return { where_in_ms_from: from || "", where_in_ms_to: to || "" };
    },
    reverseMappingFunction: (row) => {
      return row.where_in_ms_to
        ? `${row.where_in_ms_from || ""} - ${row.where_in_ms_to || ""}`
        : row.where_in_ms_from || "";
    },
  },
  REMARK: {
    ContentStructure: "comments",
  },
  LAYER: {
    ContentStructure: "layer",
  },
  "MASS/HOUR": {
    ContentStructure: "mass_hour",
    CantusStructure: "field_office",
    mappingFile: {
      field_office: "/data/mapping/mass_hour_to_cantus_office.tsv",
    },
  },
  GENRE: {
    ContentStructure: ["genre", "function_id", "subfunction_id"],
    mappingFile: {
      genre: "/data/mapping/genre_to_genre.tsv",
      function_id: "/data/mapping/genre_to_function_id.tsv",
      subfunction_id: "/data/mapping/genre_to_subfunction_id.tsv",
    },
  },
};

// Cantus Index -> eCatalogus (Content) Structure.
// Decisions (see ecatalogus_import_cantus/README.md for the full table):
//   mapped      folio, full_text, rubrics, notes, cantus_id, genre, marginalia,
//               feast, mode, differentia_database, melody
//   ignored     field_position (sequence replaces it), field_differentia (old),
//               field_finalis, field_full_text_original, field_melody_id
//   page number field_imageref_from_chant -> digital_page_number. The Cantus import
//               replaces the image node id with the page's position in the gallery
//               order (weight, then file name) before converting.
//   not a row   field_image_link (one URL per manuscript; the first page's link
//               stands for the whole manuscript)
//   sequence    handled in Converter.jsx: rows are sorted by folio + per-folio
//               sequence and numbered 1..n as sequence_in_ms.
// Cantus Services with no eCatalogus Mass/Hour: an ("in evangelio") antiphon,
// a chapter, a memorial, Historia antiphons, other, unknown. Not hours, so they
// go to comments instead of a MassHour row.
const CANTUS_OFFICE_IN_COMMENTS = ["E", "CA", "R", "H", "X", "?"];

export const CantusStructure_conv = {
  field_folio: {
    ContentStructure: "where_in_ms_from",
  },
  field_full_text: {
    ContentStructure: "formula_text_from_ms",
  },
  field_rubrics: {
    ContentStructure: "subrite_name_from_ms",
  },
  // Cantus Services that are not a Mass/Hour (see field_office) are kept here.
  field_notes_chant: {
    ContentStructure: "comments",
    mappingFunction: (row) => {
      const notes = String(row.field_notes_chant ?? "").trim();
      const office = String(row.field_office ?? "").trim();
      const kept = CANTUS_OFFICE_IN_COMMENTS.includes(office) ? `Cantus office: ${office}` : "";
      return [notes, kept].filter(Boolean).join("; ");
    },
  },
  // eCatalogus keeps it as Content.cantus_id.
  field_cantus_id: {
    ContentStructure: "cantus_id",
  },
  // Cantus Service codes (cantusdatabase.org/services) are not eCatalogus
  // Mass/Hour codes, even where the letter is the same: Cantus V is First
  // Vespers (eCatalogus V1), not eCatalogus V "Vespers (single)". MASS and D
  // go to the "(unspecified)" rows; the rest are kept in comments (above).
  // The reverse (mass_hour -> field_office) is complete, see ContentStructure_conv.
  field_office: {
    ContentStructure: "mass_hour",
    mappingFile: "/data/mapping/cantus_office_to_mass_hour.tsv",
  },
  // Cantus genre code -> eCatalogus content function (existing, or the name
  // proposed in 01_content_functions_to_create.tsv - it must be added to
  // eCatalogus before the data is uploaded).
  field_genre: {
    ContentStructure: "function_id",
    mappingFile: "/data/mapping/cantus_genre_to_function_id.tsv",
  },
  // Marginalia codes (Cantus description): L, R, T, B = left/right/top/bottom
  // margin, A = added, P = palimpsest, plus any other entry (also junk like
  // "added" or "L01") -> ADDED. Only X (erased, still legible) is not an
  // addition and stays empty.
  field_marginalia: {
    ContentStructure: "original_or_added",
    mappingFunction: (row) => {
      const v = String(row.field_marginalia ?? "").trim();
      if (!v || v.toUpperCase() === "X") return "";
      return "ADDED";
    },
  },
  // Page number in the project's page list (set by the Cantus import from the
  // gallery order, see pageNumbersForSource); empty when the page is unknown.
  field_imageref_from_chant: {
    ContentStructure: "digital_page_number",
  },
  // Feast -> rite_id of the standardised rite name. Only feasts that already
  // exist in eCatalogus resolve; the rest are listed in 02a_rite_names_to_create.tsv.
  field_feast: {
    ContentStructure: "rite_id",
    mappingFile: "/data/mapping/cantus_feast_to_rite_id.tsv",
  },
  // The Cantus database has trailing spaces in some modes ("1   ").
  field_mode: {
    ContentStructure: "chant_mode",
    mappingFunction: (row) => String(row.field_mode ?? "").trim(),
  },
  field_differentia_database: {
    ContentStructure: "chant_differentia",
  },
  field_melody: {
    ContentStructure: "melody",
  },
};
