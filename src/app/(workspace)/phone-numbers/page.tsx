import { PhoneNumbersView } from "@/components/telephony/phone-numbers-view";
import {
  getTelephonyStats,
  listAgents,
  listPhoneCalls,
  listPhoneNumbers,
  listTelephonyCarriers,
} from "@/lib/oneone-api";

export default async function PhoneNumbersPage() {
  const [numbers, agents, calls, stats, carriers] = await Promise.all([
    listPhoneNumbers(),
    listAgents(),
    listPhoneCalls(10),
    getTelephonyStats(),
    listTelephonyCarriers(),
  ]);

  return (
    <PhoneNumbersView
      items={numbers}
      agentItems={agents}
      calls={calls}
      stats={stats}
      carriers={carriers}
    />
  );
}
