/* node tests/cantusSequence.test.mjs */
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { folioSortKey, sortCantusRows } = await import(
  path.join(here, "..", "src", "utils", "cantusSequence.js")
);

assert.equal(folioSortKey("001r"), 1);
assert.equal(folioSortKey("001v"), 1.5);
assert.equal(folioSortKey("12"), 12);
assert.ok(folioSortKey("IV") < folioSortKey("001r"));
assert.equal(folioSortKey("[Lacuna]"), null);
// unnumbered leaves (Cantus "w", "x", ...) follow their folio, in order
const leaves = ["124r", "124v", "124w", "124x", "124xr", "124xv", "124xxr", "124y", "124z", "124zv", "125r"];
for (let i = 1; i < leaves.length; i++) {
  assert.ok(folioSortKey(leaves[i - 1]) < folioSortKey(leaves[i]), leaves[i]);
}
// and do not interleave with the folio above them
assert.deepEqual(
  sortCantusRows([
    { id: "w1", field_folio: "041w", field_sequence: "1" },
    { id: "v2", field_folio: "041v", field_sequence: "2" },
    { id: "v1", field_folio: "041v", field_sequence: "1" },
  ]).map((r) => r.id),
  ["v1", "v2", "w1"]
);
assert.equal(folioSortKey(""), null);

// sequence restarts per folio -> global order is folio, then sequence
const rows = [
  { id: "a", field_folio: "002r", field_sequence: "2" },
  { id: "b", field_folio: "001v", field_sequence: "1" },
  { id: "c", field_folio: "002r", field_sequence: "1" },
  { id: "d", field_folio: "001r", field_sequence: "1" },
  { id: "e", field_folio: "", field_sequence: "2" }, // inherits 001r
  { id: "f", field_folio: "001r", field_sequence: "2" },
];
assert.deepEqual(
  sortCantusRows(rows).map((r) => r.id),
  ["d", "e", "f", "b", "c", "a"] // e ties with f on (001r, 2): input order wins
);
// ties keep input order
const same = [
  { id: "x", field_folio: "001r", field_sequence: "1" },
  { id: "y", field_folio: "001r", field_sequence: "1" },
];
assert.deepEqual(sortCantusRows(same).map((r) => r.id), ["x", "y"]);
console.log("cantusSequence tests passed");
