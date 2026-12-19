# ElevenLabs synthesis for Browser Voice Preview

This optional connection replaces only private Browser Voice Preview synthesis.
Recognition still uses the agent's Deepgram Nova or Flux connection. No
assignment means the existing Deepgram synthesis path stays unchanged.
Phone calls, public widgets, and non-preview voice sessions continue using
their published Deepgram speech settings; this is not a carrier or WebRTC
adapter.

1. In **Integrations → Provider**, choose **ElevenLabs (preview synthesis)**.
   Paste a workspace-owned API key with voice read and text-to-speech access.
   The model is Eleven Flash v2.5. Use the displayed default voice ID or enter an
   ElevenLabs voice ID that your account can use.
2. Choose **Verify & connect**. This checks the voice metadata via an authenticated
   GET. It doesn't generate speech, verify text-to-speech permissions or quota,
   or call a phone number. Successful connections store only an encrypted key.
3. Under **Agent providers**, select a Deepgram recognition connection and the
   new **Browser Voice synthesis** connection. Save the assignment and start a
   new private Browser Voice preview. Check the speech engine shown in the footer.
   Choose **Use Deepgram (default)** to remove the override.

If your deployment overrides `ONEONE_PROVIDER_ALLOWED_HOSTS`, include
`api.elevenlabs.io` to offer this preset. This is a fixed HTTPS endpoint, not
a custom speech base URL. A revoked, unchecked, or unavailable selected voice
connection blocks the affected preview instead of replacing it with a different
synthesizer. Existing preview sessions keep their assigned connection, voice and
model. Before each new ElevenLabs request, the preview rechecks that the same
verified credential is still active. Rotation or revocation blocks subsequent
requests on that preview; a provider request already in flight can finish.
Start a new preview after rechecking a rotated key. Older snapshots without
this field stay on their existing path.

During a private preview, eligible generated phrases are sent to ElevenLabs over
HTTP with a 16 kHz PCM stream. The application can cancel and discard unsent
audio on interruption. This is provider-billed, subject to the selected account's
permissions, quota, and retention settings; no zero-retention claim is made. Use
fictional scripts for evaluation and verify your own data-handling requirements
before testing with real data. This path uses one request per phrase, so prosody
across phrase boundaries, naturalness, and real latency still require listening
tests; mock results do not establish them.

API references: [Voice metadata](https://elevenlabs.io/docs/api-reference/voices/get)
and [streaming synthesis](https://elevenlabs.io/docs/api-reference/text-to-speech/stream).
