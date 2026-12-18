# Workflow routing simulation

Use the interactive admin endpoint to verify a **saved v2** workflow's routing:

```http
POST /api/v1/agents/{agent_id}/workflow/simulate
Content-Type: application/json
```

```json
{
  "source": {"kind": "saved_draft"},
  "turns": [
    {
      "caller_text": "I would like to make a booking",
      "tool_outcomes": [
        {
          "tool": "check_availability",
          "status": "success",
          "result": {"slots.count": 2}
        }
      ]
    }
  ]
}
```

Use `{"kind":"published_release","release_id":"rel_…"}` to select a specific
release from the same agent and workspace. The endpoint never resolves an
implicit latest release, uses an unsaved editor graph, or creates a missing draft.
Empty and legacy graphs cannot be simulated. Saved v2 graphs that fail structural
execution validation return a redacted HTTP 422; no provider readiness is inferred.

The existing v2 evaluator uses the selected graph's exact edge priority and
current-turn tool conditions. Fixture tools must be referenced by that graph.
A fixture result can be a bounded scalar or up to 12 scalar fields using dotted
paths (up to four segments); no parent/child paths may overlap. Fixtures do not
invoke tools, providers, AI, webhooks, media, recording, or production sessions.

The response contains a deterministic SHA-256 digest of the saved schema version,
nodes and edges; their stored array ordering is preserved. It reports structural
turns and exact selected edge IDs where safely representable, including default
and explicit error branches. Unusual identifiers are masked consistently. The
selected release's ID is returned exactly. The trace excludes caller text, node
instructions and labels, condition values, tool names and results, and internal
diagnostic data. It reports why a step
waited or whether routing reached an End node, exhausted the supplied inputs, or
hit an evaluator transition fence. It is not a prediction of live agent behavior.

Bounds: 48 KiB of JSON and 8 seconds to receive it (HTTP 408 on timeout),
8 turns of at most 500 characters each, at most 6 fixture outcomes per turn,
and saved graphs up to 128 nodes, 256 edges, and 256 KiB.
The existing evaluator limits automatic per-turn and total transitions. Responses
are not cached. The endpoint does not create workflow, test, call, tool, release,
or automation audit records. Standard session and key authentication can still
update access timestamps; API keys and viewers cannot run the simulator.

## Save a routing regression test

Interactive workspace admins can save up to 50 synthetic cases per agent. Each
case stores a name, caller turns and tool fixtures, the expected transitions in
order (turn, edge ID, source node ID, target node ID), and the expected final
node ID (which may be null). A case can optionally require an End node
(`end_reached`) or require the fixture turns to run out before End
(`input_exhausted`). Existing cases that omit this check still compare only
the route and final node. Use fictional input only: unlike the simulation
response, the saved case retains the input in the workspace, including in its
data export. List and create responses return only case metadata, plus the
expected status if supplied. Delete the
case or its agent to remove it from the active workspace database. Saved
routing cases are agent configuration, not subject to call-data purges.

- `GET /api/v1/agents/{agent_id}/workflow/routing-tests` lists saved cases.
- `POST /api/v1/agents/{agent_id}/workflow/routing-tests` saves
  `{name, turns, expected_transitions, expected_end_node_id}` and returns case
  metadata. To check the outcome, also set `expected_terminal_status` to
  `end_reached` or `input_exhausted` (omit it or use null otherwise).
- `POST /api/v1/agents/{agent_id}/workflow/routing-tests/{test_id}/run` runs the
  saved inputs against a `{source}` with the same saved draft or exact release
  selector as simulation. It returns `passed`, the redacted `simulation`, and
  `first_divergence`. The divergence gives the first differing edge's zero-based
  index and expected/actual transition identities, or the final-node difference
  when the transitions match. If those match but the optional outcome does
  not, the run fails and returns `terminal_mismatch: {expected, actual}`. A
  run that reaches a transition limit is inconclusive and cannot pass.
- `DELETE /api/v1/agents/{agent_id}/workflow/routing-tests/{test_id}` deletes a case.

These checks do not verify agent wording, audio, or tool execution. Runs do not mutate the case,
workflow, or release, and do not create a call or run history.
