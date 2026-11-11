/* node tests/ecatalogus.test.mjs */
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const { mapRowsForUpload, requiredIndexes } = await import(
  path.join(here, "..", "src", "utils", "ecatalogus.js")
);

const PAGANOS = "f873d34e-2b05-501c-9cd3-863166edeb31"; // legacy 3490
const PERSECUTORES = "c6452706-885e-5aba-853f-2f2a5e78a256"; // eCatalogus id 3490
const indexes = {
  "rite-names": { byLegacyId: { 3490: PAGANOS }, byName: {} },
  formulas: { byLegacyId: { 3: "formula-3" }, byName: {} },
};

// a rite id with a migrated uuid still loads the index, so it can be checked
assert.deepEqual(requiredIndexes([{ rite_id: "3490", rite_id_uuid: PERSECUTORES }]), ["rite-names"]);
// a value that is already a uuid needs nothing
assert.deepEqual(requiredIndexes([{ rite_id: PAGANOS }]), []);

// the dictionary wins over a stale migrated uuid
let { items, errors } = mapRowsForUpload(
  [{ rite_id: "3490", rite_id_uuid: PERSECUTORES, formula_id: 3 }],
  indexes
);
assert.deepEqual(errors, []);
assert.equal(items[0].rubric_id, PAGANOS);
assert.equal(items[0].formula_id, "formula-3");

// a migrated uuid is still used when the dictionary does not know the id
({ items } = mapRowsForUpload([{ rite_id: "77", rite_id_uuid: PAGANOS }], indexes));
assert.equal(items[0].rubric_id, PAGANOS);

// chant fields
let warnings;
({ items, errors, warnings } = mapRowsForUpload(
  [
    { cantus_id: " 001001 ", chant_mode: "6TS", chant_differentia: "118a", melody: "1---g--h---4" },
    { chant_mode: "-" },
    { chant_mode: "r" },
  ],
  {}
));
assert.deepEqual(errors, []);
assert.deepEqual(items[0], {
  cantus_id: "001001",
  chant_mode_id: "6TS",
  chant_differentia_id: "118a",
  melody: "1---g--h---4",
});
assert.deepEqual(items[1], {});
assert.equal(items[2].chant_mode_id, "r");
assert.equal(warnings.length, 1);
assert.equal(warnings[0].field, "chant_mode");
assert.equal(warnings[0].value, "-");

console.log("ecatalogus tests passed");
