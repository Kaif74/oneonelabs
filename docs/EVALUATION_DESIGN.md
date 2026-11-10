# Evaluation direction

Reference supplied by the project owner:
[Pipecat Evals overview](https://docs.pipecat.ai/pipecat/evals/overview), reviewed 2026-11-10.

The documentation describes scripted scenarios with per-turn assertions and simulated
callers driven by personas/goals. Both exercise the deployed agent implementation through
an evaluation transport. Assertions can cover responses, function arguments, interruption
recovery and timing. Text mode bypasses speech services; audio mode exercises speech input
and output. Semantic assertions and simulations require a judge; simulations also require
a caller model. The harness uses an RTVI-compatible connection. This does not establish
compatibility with OneOne's current custom WebSocket protocol.

## OneOne implementation decisions

1. First replace the legacy evaluation shortcut with the same pinned execution path used
   by sessions. Record the release/configuration digest with each run.
2. Start with scripted text regressions for retrieval, guardrails, workflow and tool names,
   arguments and results. Keep deterministic checks available without a judge.
3. Evaluate Pipecat's transport/library integration when separating the voice pipeline.
   Verify APIs against the exact installed package version before adding dependencies.
4. Add optional, explicitly configured judges and simulated callers after the shared path
   works. Never silently use another connection for judging or simulation.
5. Keep actual audio/telephony qualification separate from text tests. Budget agent, judge,
   simulator and speech usage independently; enforce turn, duration and concurrency bounds.

## Implemented scripted text path

The Tests screen and `/api/v1/tests/{id}/run` use `start_session`, `process_message` and
`end_session`. Each run freezes its test definition and draft configuration or selected
published release. The run records a runtime session ID, release ID (when published),
configuration SHA-256, transcript, tool arguments/results, guardrail events, citations,
workflow state and text turn latency. Draft edits cannot change a running evaluation.

New runs use `tool_mode: "stubbed"`. Configured business tools validate arguments before
returning explicit fixtures; missing fixtures produce errors. Evaluation sessions suppress
lifecycle webhooks and production tool counters. Safe local `end_call` execution remains
available. Successful expected-tool checks require a successful result. Fixture results
test agent behavior, not the availability or correctness of the real integration.

Create a script with `POST /api/v1/tests`, for example:

```json
{
  "agent_id": "agent_example",
  "name": "Availability regression",
  "scenario": ["Is a king room available?"],
  "tool_fixtures": {
    "check_availability": {"status": "success", "result": {"available": true}}
  },
  "turn_expectations": [{
    "turn": 0,
    "text_contains": ["available"],
    "tools": [{"name": "check_availability", "arguments": {"room": "king"}}],
    "max_latency_ms": 10000
  }]
}
```

Turn indexes are zero-based. Text assertions are case-insensitive literal checks. Tool
assertions check name, success/error status and optionally exact arguments. Existing
whole-conversation criteria/forbidden phrases remain available. Unknown assertion fields
and references to nonexistent turns return validation errors.

Run with `{"target":"published","max_duration_seconds":120}`; optionally supply
`release_id` to select an older release belonging to that agent/workspace. The default
target is `draft`. `POST /api/v1/tests/run` accepts the same options for a batch, pins each
agent's release before execution and shares the duration budget across at most 50 tests.
Budget checks are cooperative; upstream timeouts use the remaining budget. This is a
synchronous text runner, not a durable job system or hard real-time execution deadline.

The configured agent LLM may be billed; text tests do not call speech services. There is
no judge, simulated caller or automatic provider fallback. Historical runs are marked
`legacy`, since they lack the shared-runtime evidence. No Pipecat CLI extra, local
judge/model download, simulation service or paid evaluation platform has been installed
or activated. Audio/RTVI integration, semantic judges and simulations remain planned.
