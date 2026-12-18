import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/lib/oneone-api.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);

test("preview is not a write; confirmed mapped import resends the same bytes and mapping", async (t) => {
  const { previewCampaignContactsCsv, importMappedCampaignContactsCsv, importCampaignContactsCsv } = exports;
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const { pathname } = new URL(url);
    calls.push({ pathname, options });
    return new Response(JSON.stringify({
      rows: 1, imported: 1, skipped: 0, invalid: 0, dnc: 0, total: 1,
      campaign_consent: "consent_withdrawn", review_receipt: "fixture-review-receipt",
    }));
  });
  const file = new File(["Display Name,Dial target\nFictional,2025550130\n"], "private-qa-name.csv");
  const mapping = { phone: "Dial target", name: "Display Name" };

  const reviewed = await previewCampaignContactsCsv(
    "camp_fixture", file, mapping, undefined, { requestReceipt: true }
  );
  assert.equal(calls.length, 1);
  const mapped = await importMappedCampaignContactsCsv("camp_fixture", file, mapping, reviewed.review_receipt);
  assert.equal(mapped.imported, 1);
  assert.equal(mapped.campaignConsent, "consent_withdrawn");
  await importCampaignContactsCsv("camp_fixture", file);

  const [preview, commit, legacy] = calls;
  assert.equal(preview.pathname, "/api/v1/campaigns/camp_fixture/contacts/import/preview");
  assert.equal(commit.pathname, "/api/v1/campaigns/camp_fixture/contacts/import/mapped");
  assert.equal(legacy.pathname, "/api/v1/campaigns/camp_fixture/contacts/import");
  assert.equal(preview.options.body.get("confirm"), null);
  assert.equal(preview.options.body.get("review"), "true");
  assert.equal(commit.options.body.get("confirm"), "true");
  assert.equal(commit.options.body.get("review_receipt"), reviewed.review_receipt);
  for (const { options } of [preview, commit]) {
    assert.deepEqual(JSON.parse(options.body.get("mapping")), mapping);
    const submitted = options.body.get("file");
    assert.equal(submitted.name, "contacts.csv");
    assert.equal(await submitted.text(), await file.text());
  }
  assert.equal(legacy.options.body.get("mapping"), null);
  assert.equal(legacy.options.body.get("confirm"), null);
  assert.equal(legacy.options.body.get("review_receipt"), null);
});
