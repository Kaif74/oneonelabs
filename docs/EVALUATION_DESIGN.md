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

This records design guidance only. No Pipecat CLI extra, local judge/model download,
simulation service or paid evaluation platform has been installed or activated.
