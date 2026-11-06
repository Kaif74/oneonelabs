import { FeatureUnavailable } from "@/components/common/feature-unavailable";

export default function AgentArchitectPage() {
  return (
    <FeatureUnavailable
      title="Architect"
      description="Describe an agent and let the platform draft its configuration."
      reason="The Architect requires a configured external design service. This deployment does not include one, so the feature is disabled."
    />
  );
}
