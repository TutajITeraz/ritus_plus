/* node tests/roundtrip.test.mjs
   Cantus Index <-> eCatalogus structure: converts both ways with the real
   conversion maps and mapping files (public/data) and checks what is kept. */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const dataDir = path.join(root, "public");

// The structures and conversion maps are .jsx modules; bundle them for node.
const { build } = await import(pathToFileURL(path.join(root, "node_modules/esbuild/lib/main.js")).href);
// inside the project, so the bundle can resolve the packages it leaves external
const outDir = fs.mkdtempSync(path.join(root, "node_modules", ".ritus-roundtrip-"));
const outFile = path.join(outDir, "bundle.mjs");
await build({
  stdin: {
    contents: `
      export { default as ContentStructure } from "./src/utils/ContentStructure.jsx";
      export { default as CantusStructure } from "./src/utils/CantusStructure.jsx";
      export { ContentStructure_conv, CantusStructure_conv } from "./src/components/ConversionDescription.jsx";
      export { convertRows } from "./src/utils/convertRows.js";
      export { sortCantusRows, sortContentRows } from "./src/utils/cantusSequence.js";
    `,
    resolveDir: root,
    loader: "js",
  },
  bundle: true,
  format: "esm",
  platform: "node",
  packages: "external",
  outfile: outFile,
  loader: { ".js": "jsx", ".jsx": "jsx" },
  logLevel: "error",
});
const lib = await import(pathToFileURL(outFile).href);
const { ContentStructure, CantusStructure, ContentStructure_conv, CantusStructure_conv, convertRows, sortCantusRows, sortContentRows } = lib;

// ---- mapping files straight from public/data (what the browser fetches) ----
const fetchMappingFile = async (filePath) => {
  const text = fs.readFileSync(path.join(dataDir, filePath), "utf8");
  const [, ...lines] = text.split(/\r?\n/).filter(Boolean);
  return new Map(lines.map((l) => l.split("\t")).map(([a, b]) => [a, b ?? ""]));
};
const toContent = async (rows) =>
  convertRows({
    sourceRows: sortCantusRows(rows),
    conversionMap: CantusStructure_conv,
    targetStructure: ContentStructure,
    targetStructureName: "ContentStructure",
    fetchMappingFile,
  });
const toCantus = async (rows) =>
  convertRows({
    sourceRows: sortContentRows(rows),
    conversionMap: ContentStructure_conv,
    targetStructure: CantusStructure,
    targetStructureName: "CantusStructure",
    fetchMappingFile,
  });

// ---- the columns the "automatic fill" and the preview rely on ----
{
  const byName = (s) => Object.fromEntries(s.map((c) => [c.name, c]));
  const content = byName(ContentStructure);
  assert.equal(content.cantus_id.lookupColumn, "formula_text_from_ms", "Cantus ID is filled from Formula Text from MS");
  assert.equal(content.cantus_id.dictionary, "cantus_ids.csv");
  assert.equal(content.cantus_preview.type, "automatic");
  assert.equal(content.cantus_preview.parentColumn, "cantus_id");
  assert.equal(content.cantus_preview.dictionary, "cantus_ids.csv");
  const cantus = byName(CantusStructure);
  assert.equal(cantus.field_cantus_id.lookupColumn, "field_full_text", "Cantus ID is filled from Full text");
  assert.equal(cantus.field_full_text.type, "text", "the typed text is shown and editable");
  assert.equal(cantus.field_cantus_preview.type, "automatic");
  assert.equal(cantus.field_cantus_preview.parentColumn, "field_cantus_id");
  // every column named in a conversion map exists in the structure it points at
  const names = (s) => new Set(s.map((c) => c.name));
  for (const [src, conv, tgt, tgtName] of [
    [ContentStructure, ContentStructure_conv, CantusStructure, "CantusStructure"],
    [CantusStructure, CantusStructure_conv, ContentStructure, "ContentStructure"],
  ]) {
    const sourceNames = names(src);
    const targetNames = names(tgt);
    for (const [field, entry] of Object.entries(conv)) {
      const spec = entry.byTarget?.[tgtName];
      const to = spec ? spec.to : entry[tgtName];
      if (!to && !spec) continue;
      assert.ok(sourceNames.has(field), `source column ${field} exists`);
      for (const t of [].concat(to ?? [])) assert.ok(targetNames.has(t), `target column ${t} exists`);
    }
  }
}

// Fields of a Cantus row that survive Cantus -> eCatalogus -> Cantus unchanged.
const KEPT = [
  "field_folio", "field_sequence", "field_office", "field_genre", "field_cantus_id", "field_full_text",
  "field_feast", "field_mode", "field_differentia_database", "field_melody", "field_rubrics",
  "field_notes_chant", "field_marginalia", "field_imageref_from_chant",
];
// Fields that eCatalogus has no place for.
const LOST = ["field_position", "field_finalis", "field_differentia", "field_full_text_original", "field_melody_id"];

const cantusRow = (o) => ({ field_folio: "", field_sequence: "1", ...o });

// ---------------------------------------------------------------------------
// 1. Cantus -> eCatalogus -> Cantus keeps every field eCatalogus can carry
// ---------------------------------------------------------------------------
{
  const source = [
    cantusRow({ field_folio: "001r", field_sequence: "1", field_office: "MASS", field_genre: "In", field_cantus_id: "g00489",
      field_full_text: "Ad te levavi animam meam*", field_feast: "Dom. 1 Adventus", field_mode: "8",
      field_rubrics: "Dominica prima", field_notes_chant: "cf. f. 2r", field_marginalia: "A",
      field_imageref_from_chant: "3", field_melody: "1---f--g", field_differentia_database: "T41" }),
    cantusRow({ field_folio: "001r", field_sequence: "2", field_office: "M", field_genre: "R", field_cantus_id: "007224",
      field_full_text: "Non auferetur*", field_feast: "Dom. 2 Adventus", field_mode: "2" }),
    // a Cantus Service that is not a Mass/Hour comes back out of the comments
    cantusRow({ field_folio: "001v", field_sequence: "1", field_office: "E", field_genre: "A", field_cantus_id: "001539",
      field_full_text: "Ave Maria gratia plena", field_notes_chant: "differentia 6" }),
    cantusRow({ field_folio: "001v", field_sequence: "2", field_office: "X", field_genre: "H", field_cantus_id: "008413",
      field_full_text: "Vox clara*" }), // X and no notes
    cantusRow({ field_folio: "002r", field_sequence: "1", field_office: "V", field_genre: "W", field_cantus_id: "008246",
      field_full_text: "Vox clamantis*", field_mode: "r" }),
    cantusRow({ field_folio: "002r", field_sequence: "2", field_office: "P", field_genre: "A", field_full_text: "" }),
    // typed text without a Cantus ID: nothing is lost, the ID stays empty
    cantusRow({ field_folio: "002v", field_sequence: "1", field_full_text: "Some chant without an ID" }),
  ];
  const content = await toContent(source);
  assert.deepEqual(content.map((r) => r.sequence_in_ms), [1, 2, 3, 4, 5, 6, 7], "one running sequence in eCatalogus");
  assert.equal(content[0].formula_text_from_ms, "Ad te levavi animam meam*");
  assert.equal(content[0].cantus_id, "g00489");
  assert.equal(content[0].mass_hour, "MASS");
  assert.equal(content[2].mass_hour, "", "E is not an hour");
  assert.equal(content[2].comments, "differentia 6; Cantus office: E");
  assert.equal(content[3].comments, "Cantus office: X");
  assert.equal(content[4].mass_hour, "V1", "Cantus V is First Vespers");
  assert.equal(content[0].original_or_added, "ADDED");

  const back = await toCantus(content);
  assert.equal(back.length, source.length);
  for (let i = 0; i < source.length; i++) {
    for (const f of KEPT) {
      assert.equal(String(back[i][f] ?? ""), String(source[i][f] ?? ""), `row ${i + 1} ${f}`);
    }
    for (const f of LOST) assert.equal(back[i][f], "", `row ${i + 1} ${f} has no counterpart`);
  }
}

// ---------------------------------------------------------------------------
// 2. What is not kept is exactly what the conversion description says
// ---------------------------------------------------------------------------
{
  const [row] = await toCantus(
    await toContent([
      cantusRow({
        field_folio: "003r", field_office: "L", field_genre: "A", field_position: "5", field_finalis: "D",
        field_differentia: "x", field_full_text_original: "orig", field_melody_id: "m1",
        field_marginalia: "L", field_mode: "-",
      }),
    ])
  );
  assert.equal(row.field_position, "");
  assert.equal(row.field_finalis, "");
  assert.equal(row.field_marginalia, "A", "L/R/T/B/P were all ADDED");
  assert.equal(row.field_office, "L");
}

// ---------------------------------------------------------------------------
// 3. eCatalogus -> Cantus -> eCatalogus keeps every field Cantus can carry
// ---------------------------------------------------------------------------
{
  const contentRows = [
    { sequence_in_ms: 2, where_in_ms_from: "001r", formula_text_from_ms: "second", cantus_id: "001539",
      function_id: "Antiphon", mass_hour: "L", rite_id: "", chant_mode: "1", comments: "cf. f. 7" },
    { sequence_in_ms: 1, where_in_ms_from: "001r", formula_text_from_ms: "first*", cantus_id: "g00489",
      function_id: "Responsorium", mass_hour: "V1", chant_mode: "2", original_or_added: "ADDED",
      subrite_name_from_ms: "Dominica", digital_page_number: "4", chant_differentia: "T41", melody: "1---a" },
    { sequence_in_ms: 3, where_in_ms_from: "001v", formula_text_from_ms: "third", mass_hour: "M3",
      function_id: "Hymn", comments: "Cantus office: E" },
  ];
  const cantus = await toCantus(contentRows);
  assert.deepEqual(cantus.map((r) => r.field_full_text), ["first*", "second", "third"], "book order from sequence_in_ms");
  assert.deepEqual(cantus.map((r) => r.field_sequence), [1, 2, 1], "Cantus numbers chants per folio");
  assert.equal(cantus[0].field_genre, "R");
  assert.equal(cantus[0].field_office, "V");
  assert.equal(cantus[0].field_marginalia, "A");
  assert.equal(cantus[2].field_office, "MASS", "M3 is coarser in Cantus (a Mass hour: MASS)");
  const back = await toContent(cantus);
  const CONTENT_KEPT = ["where_in_ms_from", "formula_text_from_ms", "cantus_id", "function_id", "chant_mode",
    "original_or_added", "subrite_name_from_ms", "digital_page_number", "chant_differentia", "melody"];
  const expected = [...contentRows].sort((a, b) => a.sequence_in_ms - b.sequence_in_ms);
  expected.forEach((src, i) => {
    for (const f of CONTENT_KEPT) assert.equal(String(back[i][f] ?? ""), String(src[f] ?? ""), `row ${i + 1} ${f}`);
    assert.equal(back[i].sequence_in_ms, i + 1);
  });
  assert.equal(back[0].mass_hour, "V1");
  assert.equal(back[0].comments, "");
}

// ---------------------------------------------------------------------------
// 4. Every value the dictionaries know survives the round trip
// ---------------------------------------------------------------------------
{
  // feast: canonical Cantus feast of every rite comes back to the same rite
  const feastToRite = await fetchMappingFile("/data/mapping/cantus_feast_to_rite_id.tsv");
  const riteToFeast = await fetchMappingFile("/data/mapping/rite_id_to_cantus_feast.tsv");
  assert.ok(riteToFeast.size > 1000);
  for (const [rite, feast] of riteToFeast) {
    assert.equal(feastToRite.get(feast), rite, `feast ${feast} -> rite ${rite}`);
  }
  // genre: the canonical Cantus code of every function maps back to that function
  const genreToFunction = await fetchMappingFile("/data/mapping/cantus_genre_to_function_id.tsv");
  const functionToGenre = await fetchMappingFile("/data/mapping/function_id_to_cantus_genre.tsv");
  assert.ok(functionToGenre.size > 100);
  for (const [fn, genre] of functionToGenre) assert.equal(genreToFunction.get(genre), fn, `genre ${genre}`);
  // every Cantus genre keeps its function (aliases such as ANT come back as the canonical code)
  for (const [genre, fn] of genreToFunction) assert.equal(genreToFunction.get(functionToGenre.get(fn)), fn, genre);
  // offices: Mass/Hour -> Cantus -> Mass/Hour is the same coarse hour
  const officeToHour = await fetchMappingFile("/data/mapping/cantus_office_to_mass_hour.tsv");
  const hourToOffice = await fetchMappingFile("/data/mapping/mass_hour_to_cantus_office.tsv");
  for (const [office, hour] of officeToHour) assert.equal(hourToOffice.get(hour), office, `office ${office}`);
}

fs.rmSync(outDir, { recursive: true, force: true });
console.log("roundtrip tests passed");
