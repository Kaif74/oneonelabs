import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

// The frontend helpers are dependency-free at runtime after type-only imports
// are stripped. Use the pinned compiler, as in the existing frontend suites.
async function moduleFrom(relativePath) {
  const text = await readFile(new URL(relativePath, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(text, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  });
  return import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
}

const { parseCampaignCsvColumns, readCampaignCsvColumns, suggestedCampaignCsvMapping } =
  await moduleFrom("../src/lib/campaign-csv-preview.ts");
const { previewCampaignContactsCsv, importCampaignContactsCsv, setApiContextProvider } =
  await moduleFrom("../src/lib/oneone-api.ts");

test("header-only, quote-aware mapping keeps column identities and ignores CSV records", async () => {
  const file = new File([
    '\uFEFFnumber,"Full, name","A ""quoted""\r\ncolumn",Phone\r\n',
    '+15550101400,Synthetic Row Name,x,+15550101401\r\n',
  ], "fixture.csv");
  const columns = await readCampaignCsvColumns(file);
  assert.deepEqual(columns.map(({ id, name }) => [id, name]), [
    ["0", "number"], ["1", "Full, name"], ["2", 'A "quoted"\r\ncolumn'], ["3", "Phone"],
  ]);
  assert.equal(columns[2].label, 'A "quoted"  column');
  assert.deepEqual(suggestedCampaignCsvMapping(columns), { phone: "3", name: "" });
  assert.ok(!JSON.stringify(columns).includes("Synthetic Row Name"));
});

test("ambiguous names are not selectable, recognized aliases use the existing precedence", () => {
  const columns = parseCampaignCsvColumns("Phone, phone,Number,to_number,full_name,name", false);
  assert.deepEqual(columns.map((column) => column.id), ["2", "3", "4", "5"]);
  assert.deepEqual(suggestedCampaignCsvMapping(columns), { phone: "2", name: "5" });
  assert.deepEqual(
    suggestedCampaignCsvMapping(parseCampaignCsvColumns("Mobile,Display name\nA,B", false)),
    { phone: "", name: "" }
  );
});

test("unreadable and over-bound headers fail closed without including header contents", async () => {
  assert.throws(() => parseCampaignCsvColumns('"private header', false), /Check the quotes/);
  assert.throws(() => parseCampaignCsvColumns("private partial header", true), /Shorten the CSV header/);
  assert.throws(() => parseCampaignCsvColumns("x,".repeat(256) + "y", false), /256 columns/);
  await assert.rejects(
    readCampaignCsvColumns(new File([new Uint8Array([255])], "fixture.csv")),
    /UTF-8/
  );
});

test("preflight uses only its explicit multipart endpoint and does not expose original file name", async (t) => {
  const data = { rows: 1, sample_issues: [], passes_contact_checks: 1 };
  const calls = [];
  setApiContextProvider(() => ({ baseUrl: "http://127.0.0.1/api/v1", headers: {}, credentials: "include" }));
  t.after(() => setApiContextProvider(null));
  t.mock.method(globalThis, "fetch", async (url, init) => {
    calls.push([url, init]);
    return Response.json(data);
  });
  const file = new File(["Phone,Name\n+15550101400,Example"], "private-label.csv");
  const mapping = { phone: "Phone", name: null };
  assert.deepEqual(await previewCampaignContactsCsv("camp/id", file, mapping), data);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "http://127.0.0.1/api/v1/campaigns/camp%2Fid/contacts/import/preview");
  assert.equal(calls[0][1].method, "POST");
  assert.equal(calls[0][1].cache, "no-store");
  assert.equal(calls[0][1].body.get("file").name, "contacts.csv");
  assert.equal(calls[0][1].body.get("mapping"), JSON.stringify(mapping));

  await importCampaignContactsCsv("camp/id", file);
  assert.equal(calls[1][0], "http://127.0.0.1/api/v1/campaigns/camp%2Fid/contacts/import");
  assert.equal(calls[1][1].body.has("mapping"), false);
  assert.equal(calls[1][1].body.get("file").name, "private-label.csv");
});

test("closing can abort the in-flight request without retrying", async (t) => {
  const controller = new AbortController();
  const calls = t.mock.method(globalThis, "fetch", async (_url, init) => {
    return await new Promise((_, reject) => {
      if (init.signal.aborted) reject(new DOMException("aborted", "AbortError"));
      else init.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), { once: true });
    });
  });
  const pending = previewCampaignContactsCsv(
    "camp", new File(["phone\n+15550101400"], "fixture.csv"), { phone: "phone", name: null }, controller.signal
  );
  controller.abort();
  await assert.rejects(pending);
  assert.equal(calls.mock.callCount(), 1);
});
