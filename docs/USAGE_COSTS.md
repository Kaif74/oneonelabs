# Usage costs and spending gates

Observed work in this implementation used local containers and deterministic speech/LLM
adapters. **Real speech minutes: 0; carrier calls: 0; AWS resources created: 0; new paid
subscriptions or purchases: 0.** Docker Desktop and already-cached PostgreSQL/Redis images
were used locally. This is not a measurement of provider voice quality or cloud cost.

## Ordinary-price inputs

USD list-price inputs checked 2026-11-10. Refresh them for the customer's region/account
before a budget is approved. Promotional credits, free tiers and temporary matching-credit
offers are intentionally excluded.

| Service | Ordinary input | Source |
| --- | --- | --- |
| Deepgram Nova-3 multilingual streaming | $0.0092 / input audio minute | [Deepgram pricing](https://deepgram.com/pricing) |
| Deepgram Flux TTS | $0.045 / 1,000 generated text characters | [Deepgram pricing](https://deepgram.com/pricing) |
| Twilio US local outbound voice | $0.014 / minute | [Twilio US pricing](https://www.twilio.com/en-us/voice/pricing/us) |
| Twilio US local inbound voice | $0.0085 / minute | [Twilio US pricing](https://www.twilio.com/en-us/voice/pricing/us) |
| Twilio US local number | $1.15 / month | [Twilio US pricing](https://www.twilio.com/en-us/voice/pricing/us) |
| LLM | Configured provider/model input-token + output-token rates | Capture exact model/rate/version in the qualification record |
| AWS CPU/storage/network | Region-specific measured host hours, EBS, S3, requests, backup and egress | Obtain a dated AWS Calculator estimate before acceptance; no instance size is certified |

Example planning arithmetic: 1,000 input-audio minutes and 250,000 TTS characters cost
$9.20 + $11.25 = **$20.45 for speech**. Adding 1,000 US local outbound carrier minutes adds
$14, for $34.45 before LLM, cloud, number rental, Media Streams, recording/storage, transfers,
taxes and other charges. This is an illustrative workload, not measured call economics.
Carrier direction/destination, number type, billable rounding and multi-leg calls change cost.

Use:

```text
speech = STT_input_minutes × STT_rate + TTS_characters / 1000 × TTS_rate
llm = input_tokens / pricing_unit × input_rate + output_tokens / pricing_unit × output_rate
carrier = sum(billable_minutes_per_leg × destination_rate) + numbers + media/recording add-ons
cloud = instance_hours × host_rate + disks + S3 + requests + backup + egress + taxes
customer_operating_cost = speech + llm + carrier + cloud
```

OneOne software/support access fees are separate and undecided. Expiring software access
does not shut down a customer's cloud resources or cancel their carrier/provider subscriptions.

## Before any real qualification run

- Verify the actual Deepgram project's remaining credit, STT/TTS permissions and concurrency.
  Public trial advertising does not establish an existing account's balance.
- Verify the user's actual LocalStack Student terms and S3/IAM/CloudFormation/EC2 behavior
  needed by the eventual package. The [plan documentation](https://docs.localstack.cloud/aws/licensing/)
  is a starting point, not proof of account entitlement or permitted commercial use.
- Agree a separate capped AWS/carrier budget, region, runtime/teardown deadline and named
  destinations. Do not purchase additional services to complete local development.
- Record duration/characters/tokens, calls/legs, provider request IDs (no secrets/content),
  timestamps, ordinary prices, estimated cost, observed invoices and failures. Bound test
  duration and concurrency and tear down only the resources created for the approved run.
- Obtain written paid-pilot acceptance criteria before storefront/broad-release work.

Account-specific credit/entitlement checks and real spend tests remain pending because this
session has no authenticated Deepgram/LocalStack account connection or approved AWS/carrier cap.
