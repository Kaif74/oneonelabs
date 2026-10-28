export interface CreateAgentInput {
  name: string;
  description: string;
  voiceId: string;
  voiceName: string;
  template: string;
}

export interface CreatedAgent {
  id: string;
  name: string;
}

const API_BASE = (
  process.env.NEXT_PUBLIC_ONEONE_API_URL ?? "http://localhost:8000/api/v1"
).replace(/\/$/, "");

const TEMPLATES: Record<
  string,
  { color: string; tags: string[]; first_message: string; system_prompt: string }
> = {
  support: {
    color: "emerald",
    tags: ["support", "inbound"],
    first_message: "Hi, you've reached support. What can I help you with today?",
    system_prompt:
      "You are a support agent. Identify the customer's issue, search the knowledge base, attempt first-line resolution, and escalate with a concise summary when needed.",
  },
  booking: {
    color: "amber",
    tags: ["booking", "inbound"],
    first_message: "Hi! I can help with availability, bookings, and changes. What do you need?",
    system_prompt:
      "You are a booking agent. Help callers check availability and make, change, or cancel reservations. Confirm every booking clearly.",
  },
  sales: {
    color: "violet",
    tags: ["sales", "outbound"],
    first_message: "Hi, I'm calling about your recent request. Do you have two minutes to chat?",
    system_prompt:
      "You are an outbound sales agent. Qualify each lead against BANT, stay concise, and book a demo when the lead is a fit.",
  },
  reminders: {
    color: "blue",
    tags: ["reminders", "outbound"],
    first_message: "Hi, this is a quick reminder about your upcoming appointment.",
    system_prompt:
      "You are an appointment reminder agent. Confirm the appointment, offer to reschedule, and avoid discussing confidential details.",
  },
};

export async function createAgent(input: CreateAgentInput): Promise<CreatedAgent> {
  const template = TEMPLATES[input.template] ?? {
    color: "stone",
    tags: [],
    first_message: "",
    system_prompt: "",
  };
  const response = await fetch(`${API_BASE}/agents`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: input.name,
      description: input.description,
      voice_id: input.voiceId,
      voice_name: input.voiceName,
      ...template,
    }),
  });
  if (!response.ok) {
    let detail = `Could not create the agent (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) detail = body.detail;
    } catch {
      // Keep the status-based message when the body is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as CreatedAgent;
}
