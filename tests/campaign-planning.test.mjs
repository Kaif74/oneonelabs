import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/campaign-planning.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
});
const { createCampaignPlanLabel, getCampaignPlanningTimeZone, tomorrowCampaignPlan } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("tomorrow at 9 uses the workspace offset after each DST transition", () => {
  const spring = new Date("2027-03-13T17:30:00Z");
  assert.equal(tomorrowCampaignPlan("UTC", spring), "2027-03-14T09:00:00.000Z");
  assert.equal(tomorrowCampaignPlan("America/New_York", spring), "2027-03-14T13:00:00.000Z");
  assert.equal(
    tomorrowCampaignPlan("America/New_York", new Date("2027-11-06T17:30:00Z")),
    "2027-11-07T14:00:00.000Z"
  );
});

test("tomorrow follows the workspace calendar when it differs from UTC", () => {
  assert.equal(
    tomorrowCampaignPlan("Asia/Kathmandu", new Date("2026-12-31T22:30:00Z")),
    "2027-01-02T03:15:00.000Z"
  );
  assert.equal(
    tomorrowCampaignPlan("Pacific/Honolulu", new Date("2027-04-03T03:30:00Z")),
    "2027-04-03T19:00:00.000Z"
  );
});

test("missing or invalid timezones and skipped local dates do not silently schedule", () => {
  assert.equal(getCampaignPlanningTimeZone("America/New_York"), "America/New_York");
  assert.equal(getCampaignPlanningTimeZone(""), null);
  assert.equal(getCampaignPlanningTimeZone("not/a-zone"), null);
  assert.equal(getCampaignPlanningTimeZone("+05:30"), null);
  assert.equal(tomorrowCampaignPlan(null, new Date("2027-03-13T17:30:00Z")), null);
  assert.equal(tomorrowCampaignPlan("+05:30", new Date("2027-03-13T17:30:00Z")), null);
  assert.equal(tomorrowCampaignPlan("UTC", new Date("invalid")), null);
  assert.equal(tomorrowCampaignPlan("Pacific/Apia", new Date("2011-12-29T20:00:00Z")), null);
});

test("planned time is shown only before launch, never as an actual start time", () => {
  const startDate = "2027-03-14T13:00:00.000Z";
  const label = createCampaignPlanLabel("America/New_York");
  assert.match(label({ status: "scheduled", startDate }), /Planned for .*9:00\sAM \(America\/New_York\) · manual launch required/);
  assert.match(createCampaignPlanLabel(null)({ status: "scheduled", startDate }), /1:00\sPM \(UTC\)/);
  assert.equal(label({ status: "scheduled", startDate: "invalid" }), "Manual launch required");
  assert.equal(label({ status: "draft", startDate: null }), "Manual launch required");
  for (const status of ["running", "paused", "completed"]) {
    assert.equal(label({ status, startDate }), null);
  }
});
