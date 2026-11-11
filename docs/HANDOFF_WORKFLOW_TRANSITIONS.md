# Build handoff for validated workflow transitions

Start from `main` at merge commit `1acd950`, or its current descendant after fetching
GitHub. Use `feature/workflow-transitions` as the implementation branch. Commit coherent
checkpoints and push them to GitHub so they can be reviewed and reverted individually.
Return the branch or PR for review when the acceptance checks below pass.

## Expected outcome

An agent stays on a workflow step until its configured completion condition is satisfied.
Logic branches use validated conditions. Tool steps advance from actual tool execution
evidence. Preview, published sessions and scripted evaluations share this behavior.

For example, a booking flow asks for required information, waits when the reply is
insufficient, calls its configured tool, follows the configured error branch on failure,
and reaches its closing step after the success condition passes. A generated sentence
claiming that a tool succeeded cannot satisfy a tool-success condition.

## Current implementation

- `backend/app/workflow_engine.py` reads the stored graph, generates prompt guidance and
  advances state. `_next_node_id` uses label substrings for logic and otherwise chooses
  the first outgoing edge. `advance_state` currently runs after a generated reply.
- `prepare_turn` can mark a turn terminal simply because the next node is an end node.
  This must account for the transition condition being satisfied.
- `backend/app/runtime.py` calls `prepare_turn` and `advance_state` in the shared message
  path. It already has actual tool events, input/output guardrail outcomes, cancellation
  checks, a per-session Redis turn lock and persisted `RuntimeSession.workflow_state`.
- `backend/app/api/routes/workflow.py` exposes GET/PUT
  `/api/v1/agents/{agent_id}/workflow`. `AgentWorkflowUpdate` in `app/schemas.py` currently
  accepts lists of arbitrary dictionaries.
- `backend/app/publication.py` freezes workflows into immutable releases. Runtime
  sessions freeze their starting configuration. Published snapshots already exist.
- `backend/app/evals.py` uses the shared session engine and records workflow state in
  per-turn evidence. Evaluation business tools use fixtures and suppress webhooks.
- `src/components/workflow/workflow-view.tsx` owns the editor. Related contracts are in
  `src/lib/types.ts` and `src/lib/oneone-api.ts`. Node kinds are `trigger`, `agent`, `tool`,
  `logic`, `transfer` and `end`. The frontend currently types config values as strings.
- `backend/tests/test_runtime.py::test_workflow_guidance_advances_and_ends` covers the
  old turn-by-turn progression. Publication and evaluation regressions are in
  `backend/tests/test_byok.py`.

Read `AGENTS.md`, the relevant installed Next.js guides and the current source before
editing. The knowledge-ingestion work is merged and has its own worker/recovery services.

## Required implementation

1. Define a small, typed and versioned workflow/condition contract. Validate node and edge
   IDs, supported kinds, endpoints, entry rules, terminal rules, tool references and
   condition payloads. Empty workflows must continue to work. Invalid executable graphs
   must produce actionable errors before publication or session admission. Keep saved
   drafts readable and make validation feedback available in the editor.
2. Implement explicit deterministic conditions for this slice. Include caller-text
   matching and tool-call status/result checks with typed literal comparisons against
   structured result fields. Specify matching, missing-field, type and branch-priority
   semantics. Display labels remain presentation data. Evaluate conditions through safe
   operators with bounded work. Arbitrary code or expression evaluation is unnecessary.
3. Give agent/tool steps explicit completion behavior. An unmet condition keeps the
   current step active. Tool conditions use the matching tool's actual current-turn
   status and validated result. A missing, disabled, failed or unavailable tool must
   remain waiting or take an explicitly configured failure branch. Tool steps continue
   to use the shared tool executor and its argument validation.
4. Make branch selection deterministic, including fallback and multiple-match cases.
   Define whether a step consumes caller input or is an automatic transition. Bound
   automatic transitions per turn and transitions per session so cycles cannot consume
   unbounded work. A bounded history list alone is insufficient as a loop counter.
5. Persist state and bounded transition evidence through the normal turn finalization
   path. Capture source/target step, reason, turn identity and relevant tool-call ID.
   Provider failure, cancellation and guardrail blocking must preserve the appropriate
   waiting state. Reaching an end node must follow a satisfied transition. Keep existing
   successful `end_call` behavior working. Do not add automatic retries of business tools
   as part of workflow advancement.
6. Preserve the configuration/version behavior of existing published releases and active
   sessions. Explicitly handle old unversioned graphs and stored state. Provide a
   documented compatibility/migration path, including how drafts adopt the new contract.
   Editing or republishing must continue to affect subsequent sessions. Apply validation
   through the normal save/publication/session entry points as appropriate.
7. Extend the editor and API client so a user can configure the supported conditions,
   completion behavior, branches and tool selection, then save and reload them without
   losing structured values. Surface validation failures and failed saves. Keep the
   existing editor layout and typography unless a change is necessary for these controls.
8. Expose transition evidence through existing runtime/evaluation responses where needed.
   Scripted evaluations must verify the same transitions and tool failures as preview.
   Add focused regressions for the behaviors listed below and update affected old tests
   according to the explicit compatibility policy.

## Acceptance checks

- A configured completion condition fails on an insufficient reply and passes on a later
  matching reply. The session stays on the same step until the condition passes.
- A tool step advances after a matching successful execution/result. Missing tools,
  invalid arguments, error results and mismatched result fields follow the documented
  waiting/error behavior. Unrelated or earlier tool calls cannot satisfy the step.
- Logic branches and fallback are deterministic. Malformed conditions, duplicate IDs,
  dangling edges and invalid tool bindings produce useful validation errors.
- Cycles terminate at a defined execution bound with persisted diagnostic evidence.
- Provider errors, input/output blocking and interruption/cancellation preserve consistent
  state. Tests cover premature closing and confirm that failed prerequisites cannot end
  the session through an adjacent end node.
- A draft edit and republication during a session preserve its pinned workflow behavior.
  New sessions pick up the new graph. Existing unversioned snapshots follow the documented
  compatibility policy. Agents with an empty workflow still converse normally.
- The same scenario passes through the normal preview/message API and the shared eval
  path with tool fixtures. The editor saves and reloads conditions accurately.
- Workspace ownership and current role permissions apply to graph edits, referenced tools
  and runtime/evaluation evidence. Exercise PostgreSQL using the restricted runtime role
  for any changed persistence/concurrency behavior.
- Run relevant new regressions, the existing backend suite, frontend type checking and
  production build, and lint. If schema changes are necessary, verify migration
  upgrade/downgrade/upgrade on disposable PostgreSQL and SQLite databases.

Use deterministic provider/tool adapters for this work. Continue local development
without purchasing services or using paid provider credit. The shared eval path supports
these checks with explicit fixtures.

## Scope and review handback

This handoff covers workflow execution and its editing/validation experience. Separate
voice workers, live carrier transfers, campaign dispatch, embedding/index redesign,
installation and licensing are subsequent work. Existing transfer integration reports
unavailability, so workflow evidence must accurately reflect that result.

Return commit hashes and the GitHub branch/PR, a concise description of condition/branch
semantics, legacy compatibility decisions, API/schema changes, exact verification results
and any remaining failures or limitations. Update the implementation status and operator
notes for the behavior actually delivered. Continue to distinguish tested local workflow
behavior from English/Hindi speech and telephony qualification.
