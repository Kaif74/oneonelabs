import { FeatureUnavailable } from "@/components/common/feature-unavailable";

export default function WhatsAppPage() {
  return (
    <FeatureUnavailable
      title="WhatsApp"
      description="Answer WhatsApp messages with a grounded agent."
      reason="WhatsApp requires a Meta Business account and Cloud API credentials. None are configured for this deployment, so the channel is disabled."
    />
  );
}
