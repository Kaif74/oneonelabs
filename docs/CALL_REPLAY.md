# Call replay evidence API

`GET /api/v1/replay/calls/{call_id}` reads the timeline already saved for a
phone call. It requires an interactive workspace owner or admin session.
Developer API keys cannot access it. A missing or foreign call returns 404.
Responses are private and not cacheable.

- **Call:** stored direction, status, start/end, and duration once known.
- **Carrier:** latest 100 recorded inbound/status receipts, ordered by received
  time. A distinct carrier timestamp is returned only when recorded.
- **Workflow:** latest 50 stored transitions in saved order. Includes node IDs,
  turn, and the condition **type**, but not condition operands or caller text.
  These records have no timestamps and are not merged into a fake chronology.
- **Tools:** latest 100 stored tool calls ordered by creation time: reference,
  result status, status code, attempts, and measured execution time. Links
  from workflow transitions are shown only if the tool event is in this response.
- **Release:** the original runtime release ID when the exact same-workspace
  phone link is still available. It never substitutes a current release.

`coverage` describes the returned evidence, not what happened on the call:
`recorded` means entries exist, `partial` indicates known truncation or invalid
stored transitions, and `not_recorded` means there are no qualifying records.
Old, in-progress, or purged sessions can have incomplete evidence.

This endpoint does not load or return recordings, transcripts, phone numbers,
carrier payloads, prompts, tool arguments, tool responses, or raw errors. It
does not replay audio, start a session, make a carrier request, or execute any
tool. Creating editable, redacted regression fixtures is a separate follow-up.
