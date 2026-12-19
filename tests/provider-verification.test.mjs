import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

function loadFile(file, dependencies = {}, fetch = globalThis.fetch) {
  const source = readFileSync(new URL(`../src/lib/${file}.ts`, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  new Function("require", "exports", "fetch", outputText)((id) => dependencies[id], exports, fetch);
  return exports;
}

const OPENAI = {
  id: "openai", kind: "llm", label: "OpenAI", known: true, endpoint: "https://api.openai.com/v1",
  verify_and_connect: false, default_model: null, models: ["gpt-4o-mini"], docs_url: null,
};

const GROQ = {
  ...OPENAI, id: "groq", label: "Groq", endpoint: "https://api.groq.com/openai/v1",
  verify_and_connect: true, default_model: "openai/gpt-oss-20b",
  models: ["openai/gpt-oss-20b", "openai/gpt-oss-120b"],
};

const API_KEY = "synthetic-test-only-not-a-secret";

function harness(reply) {
  const calls = [];
  const api = loadFile("oneone-api", {}, async (url, init) => {
    calls.push({ url, ...init });
    return typeof reply === "function" ? reply(init) : reply;
  });
  api.setApiContextProvider(() => ({
    baseUrl: "https://local.example/api/v1",
    headers: { "X-Test-Workspace": "workspace" }, credentials: "include",
  }));
  return { calls, api, client: loadFile("provider-client", { "./oneone-api": api }) };
}

function response(data, status = 201) {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}

function verified(preset = GROQ, model = preset.default_model, changes = {}) {
  return {
    connection: {
      id: "test-conn", name: preset.label, kind: "llm", model, endpoint: preset.endpoint,
      has_credentials: true, status: "untested", voice: "",
    },
    verification: { state: "verified", capability: "llm", mode: "inference", model },
    ...changes,
  };
}

test("only the known, server-enabled Groq preset with a listed default supports verification", () => {
  const { client } = harness();
  assert.equal(client.isVerifiablePreset(GROQ), true);
  for (const preset of [
    undefined, OPENAI, { ...GROQ, id: OPENAI.id }, { ...GROQ, verify_and_connect: false },
    { ...GROQ, verify_and_connect: undefined }, { ...GROQ, default_model: null },
    { ...GROQ, default_model: " " }, { ...GROQ, default_model: "unlisted-model" },
    { ...GROQ, models: undefined }, { ...GROQ, known: false }, { ...GROQ, id: "custom" },
    { ...GROQ, id: "deepgram", kind: "speech" },
  ]) assert.equal(client.isVerifiablePreset(preset), false);
});

test("provider setup requires an interactive owner or admin role", () => {
  const { client } = harness();
  for (const role of ["owner", "admin"]) {
    assert.equal(client.canUseProviderSetup({ authMode: "session", role }), true);
    assert.equal(client.canUseProviderSetup({ authMode: "api_key", role }), false);
  }
  for (const session of [
    null, undefined, { authMode: "session" }, { role: "owner" },
    { authMode: "session", role: "member" }, { authMode: "session", role: "viewer" },
    { authMode: "session", role: "unknown" },
  ]) assert.equal(client.canUseProviderSetup(session), false);
});

test("uses the supported POST with the shown default and never sends an endpoint or key in URL/headers", async () => {
  const { calls, client } = harness(response(verified()));
  const result = await client.verifyAndConnectProvider(GROQ, API_KEY, {});
  assert.equal(result.verification.model, GROQ.default_model);
  assert.equal(result.connection.status, "untested");
  assert.equal(calls.length, 1);
  const [request] = calls;
  assert.equal(request.url, "https://local.example/api/v1/provider-connections/verify-and-connect");
  assert.equal(request.method, "POST");
  assert.equal(request.credentials, "include");
  assert.equal(request.headers["X-Test-Workspace"], "workspace");
  assert.ok(!JSON.stringify(request.headers).includes(API_KEY));
  assert.deepEqual(JSON.parse(request.body), { provider: "groq", api_key: API_KEY, model: GROQ.default_model });
});

test("a backend rollout cannot substitute a different billed default for the model shown", async () => {
  const { client } = harness((request) => {
    const model = JSON.parse(request.body).model || "new-backend-default";
    return response(verified(GROQ, model));
  });
  const result = await client.verifyAndConnectProvider(GROQ, API_KEY, {});
  assert.equal(result.verification.model, GROQ.default_model);
});

test("a curated alternate Groq model and optional name use the same fixed-preset POST", async () => {
  const model = GROQ.models[1];
  const { calls, client } = harness(response(verified(GROQ, model)));
  await client.verifyAndConnectProvider(GROQ, API_KEY, { model, name: "My Groq" });
  assert.deepEqual(JSON.parse(calls[0].body), { provider: "groq", api_key: API_KEY, model, name: "My Groq" });
});

test("an unsupported Groq model is rejected before any verification request", async () => {
  const { calls, client } = harness();
  await assert.rejects(client.verifyAndConnectProvider(GROQ, API_KEY, { model: "unlisted-model" }),
    (error) => error.code === "provider_model_unsupported");
  assert.equal(calls.length, 0);
});

test("never treats missing, mismatched, credential-less or access-only success as inference evidence", async () => {
  for (const payload of [
    null, { connection: verified().connection }, verified(GROQ, GROQ.models[1]),
    verified(GROQ, GROQ.default_model, { verification: { ...verified().verification, mode: "access" } }),
    verified(GROQ, GROQ.default_model, { connection: { ...verified().connection, has_credentials: false } }),
    verified(GROQ, GROQ.default_model, { connection: { ...verified().connection, endpoint: "https://wrong.example/v1" } }),
  ]) {
    const { client } = harness(response(payload));
    await assert.rejects(client.verifyAndConnectProvider(GROQ, API_KEY, {}), (error) =>
      client.verificationErrorMessage(error).includes("check your saved connections"));
  }
});

test("preserves safe provider error codes for actionable UI without displaying raw messages", async () => {
  const cases = [
    [422, "provider_auth_rejected", /rejected this key/], [422, "provider_model_unavailable", /selected model/],
    [429, "provider_rate_limited", /quota/], [502, "provider_unavailable", /usable response/],
    [504, "provider_timeout", /too long/], [403, "provider_disabled", /not enabled/],
    [503, "verification_unavailable", /ask an admin/],
    [422, "provider_model_unsupported", /listed model/],
    [413, "verification_request_too_large", /too large/],
    [408, "verification_request_timeout", /did not receive/],
    [400, "verification_interrupted", /interrupted/],
    [429, "verification_busy", /Too many/], [403, undefined, /owners and admins/],
    [404, undefined, /Verification is unavailable/], [500, undefined, /check your saved connections/],
  ];
  for (const [status, code, pattern] of cases) {
    const { client } = harness(response({ detail: { code, message: API_KEY } }, status));
    await assert.rejects(client.verifyAndConnectProvider(GROQ, API_KEY, {}), (error) => {
      assert.equal(error.code, code);
      const message = client.verificationErrorMessage(error);
      assert.match(message, pattern);
      assert.ok(!message.includes(API_KEY));
      return true;
    });
  }
});

const ELEVENLABS = {
  ...OPENAI, id: "elevenlabs", label: "ElevenLabs", kind: "tts", endpoint: "https://api.elevenlabs.io",
  verify_and_connect: true, default_model: "eleven_flash_v2_5", models: ["eleven_flash_v2_5"],
};

const TEST_VOICE = "JBFqnCBsd6RMkjVDRZzb";

function checkedVoice(voice = TEST_VOICE) {
  return {
    connection: {
      ...verified(ELEVENLABS).connection,
      kind: "tts",
      voice,
      status: "connected",
    },
    verification: {
      state: "verified", capability: "tts", mode: "voice_metadata",
      model: ELEVENLABS.default_model, voice,
    },
  };
}

test("ElevenLabs pins the voice and treats metadata evidence separately from inference", async () => {
  const { client, calls } = harness(response(checkedVoice()));
  assert.equal(client.isVerifiablePreset(ELEVENLABS), true);
  assert.equal(client.isVerifiablePreset({ ...ELEVENLABS, endpoint: "https://wrong.example" }), false);
  const result = await client.verifyAndConnectProvider(ELEVENLABS, API_KEY, {});
  assert.equal(result.verification.mode, "voice_metadata");
  assert.deepEqual(JSON.parse(calls[0].body), {
    provider: "elevenlabs", api_key: API_KEY, model: ELEVENLABS.default_model, voice: TEST_VOICE,
  });
});

test("ElevenLabs rejects metadata for a different voice and uses safe error copy", async () => {
  const { client } = harness(response(checkedVoice("abcdefghijklmnopqrst")));
  await assert.rejects(client.verifyAndConnectProvider(ELEVENLABS, API_KEY, {}));

  const { client: denied } = harness(response({
    detail: { code: "provider_voice_unavailable", message: API_KEY },
  }, 422));
  await assert.rejects(denied.verifyAndConnectProvider(ELEVENLABS, API_KEY, { voice: TEST_VOICE }), (error) => {
    const message = denied.verificationErrorMessage(error);
    assert.match(message, /voice ID/);
    assert.ok(!message.includes(API_KEY));
    return true;
  });
});
