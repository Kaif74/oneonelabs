# External actions in Agent Preview

The browser Preview still uses the current saved agent draft, can send input to the
configured model and speech providers, can consume quota, and saves its transcript.
It is not an offline mode. External agent tools and workspace lifecycle webhooks
are disabled for sessions recorded as Preview, for both text and voice.

Preview may end its own session using an enabled built-in `end_call` or the End
button. This does not transfer or dial a call, send a webhook, or change the
production tool counters or call logs. An unavailable external tool never returns
a simulated success: use an evaluation with an explicit fixture to rehearse tool
results. These short-lived evaluation fixtures and their run records are unchanged.

Published web/phone sessions and the authorized, explicit Tools > Test action keep
their existing behavior. This policy does not recall webhook deliveries already
queued before rollout. There is no live-tool override for Agent Preview.
