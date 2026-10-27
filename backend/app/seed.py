from datetime import timedelta

from sqlmodel import Session

from app.models import Agent, Conversation, utcnow

TRANSCRIPT_CANCELLATION = [
    {
        "id": "c1",
        "role": "agent",
        "text": "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help?",
        "time": "0:00",
    },
    {
        "id": "c2",
        "role": "user",
        "text": "I need to cancel my reservation for this weekend.",
        "time": "0:06",
    },
    {
        "id": "c3",
        "role": "agent",
        "text": "I can help with that. May I have the name on the booking?",
        "time": "0:11",
    },
    {
        "id": "c4",
        "role": "tool",
        "text": "lookup_reservation returned reservation for James Okafor, Oct 31 - Nov 2.",
        "time": "0:24",
        "tool_name": "lookup_reservation",
        "tool_status": "success",
        "latency_ms": 412,
    },
    {
        "id": "c5",
        "role": "agent",
        "text": (
            "Found it. It's outside the 48-hour window, so there is no cancellation fee. "
            "I've cancelled it and sent a confirmation email."
        ),
        "time": "0:31",
    },
]

TRANSCRIPT_ESCALATION = [
    {
        "id": "e1",
        "role": "agent",
        "text": "Thanks for calling Innl's Boutique Hotel. How can I help?",
        "time": "0:00",
    },
    {
        "id": "e2",
        "role": "user",
        "text": "There's a charge on my card I don't recognize.",
        "time": "0:08",
    },
    {
        "id": "e3",
        "role": "agent",
        "text": (
            "I'm sorry about that. I'll connect you with the front desk manager who can "
            "review the charge with you."
        ),
        "time": "0:16",
    },
    {
        "id": "e4",
        "role": "system",
        "text": "Warm transfer to Front desk manager.",
        "time": "0:22",
    },
]

TRANSCRIPT_BOOKING = [
    {
        "id": "b1",
        "role": "agent",
        "text": "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help today?",
        "time": "0:00",
    },
    {
        "id": "b2",
        "role": "user",
        "text": "Do you have a king room for October 30th for two nights?",
        "time": "0:07",
    },
    {
        "id": "b3",
        "role": "tool",
        "text": "check_availability returned Deluxe King at $189/night.",
        "time": "0:14",
        "tool_name": "check_availability",
        "tool_status": "success",
        "latency_ms": 380,
    },
    {
        "id": "b4",
        "role": "agent",
        "text": "Yes, we have a deluxe king at $189 per night. Would you like me to hold it?",
        "time": "0:18",
    },
    {
        "id": "b5",
        "role": "user",
        "text": "Yes please. Breakfast too.",
        "time": "0:27",
    },
]


def seed_demo_data(session: Session) -> None:
    now = utcnow()

    agents = [
        Agent(
            id="hotel-reservation-agent",
            name="Hotel Reservation Agent",
            description=(
                "Handles room availability, bookings, and cancellations for Innl's Boutique Hotel."
            ),
            initials="HR",
            color="amber",
            status="active",
            updated_at=now - timedelta(minutes=12),
            voice_id="aria",
            voice_name="Aria",
            llm_provider="Local / vLLM",
            llm_model="Qwen 3 32B",
            language="English (US)",
            temperature=0.6,
            tags=["hospitality", "booking", "inbound"],
            first_message=(
                "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help you today?"
            ),
            system_prompt=(
                "You are Aria, the front desk voice assistant for Innl's Boutique Hotel in "
                "San Francisco.\n\nYour job:\n- Help guests check availability and make, "
                "change, or cancel reservations.\n- Answer questions about rooms, rates, "
                "policies, amenities, and parking.\n- Collect the guest's name, email, dates, "
                "and room preference before booking.\n- Confirm every reservation clearly and "
                "remind guests that a confirmation email will follow.\n\nTone: warm, concise, "
                "and professional. Never invent availability. Always call check_availability "
                "before quoting a room."
            ),
            metrics={
                "conversations": 128,
                "conversations_change": 12.4,
                "success_rate": 86,
                "avg_duration_sec": 222,
                "total_cost": 23.04,
                "avg_cost": 0.18,
                "llm_cost": 9.47,
                "csat": 4.7,
            },
            setup={
                "voice": True,
                "prompt": True,
                "knowledge": True,
                "tools": True,
                "test": True,
            },
        ),
        Agent(
            id="lead-qualification-agent",
            name="Lead Qualification Agent",
            description=(
                "Calls inbound marketing leads, qualifies budget and intent, then books a demo."
            ),
            initials="LQ",
            color="violet",
            status="active",
            updated_at=now - timedelta(hours=2),
            voice_id="atlas",
            voice_name="Atlas",
            llm_provider="Groq (BYOK)",
            llm_model="Llama 3.3 70B",
            language="English (US)",
            temperature=0.7,
            tags=["sales", "outbound", "qualification"],
            first_message=(
                "Hi, this is Atlas from OneOne Labs. You downloaded our voice AI guide - do "
                "you have two minutes to chat?"
            ),
            system_prompt=(
                "You are Atlas, a friendly outbound sales development representative for OneOne "
                "Labs. Qualify each lead against the BANT framework, stay concise, and book a "
                "demo with an account executive when the lead is a fit."
            ),
            metrics={
                "conversations": 342,
                "conversations_change": 8.7,
                "success_rate": 72,
                "avg_duration_sec": 164,
                "total_cost": 48.57,
                "avg_cost": 0.14,
                "llm_cost": 17.22,
                "csat": 4.4,
            },
            setup={
                "voice": True,
                "prompt": True,
                "knowledge": True,
                "tools": True,
                "test": False,
            },
        ),
        Agent(
            id="support-triage-agent",
            name="Support Triage Agent",
            description=(
                "Classifies support requests, resolves common issues, and routes the rest to "
                "the right team."
            ),
            initials="ST",
            color="emerald",
            status="draft",
            updated_at=now - timedelta(days=1),
            voice_id="nova",
            voice_name="Nova",
            llm_provider="Ollama (local)",
            llm_model="Llama 3.1 8B",
            language="English (US)",
            temperature=0.5,
            tags=["support", "triage", "inbound"],
            first_message=(
                "Hi, you've reached OneOne support. Tell me what's going on and I'll get you "
                "to the right place."
            ),
            system_prompt=(
                "You are Nova, a support triage agent. Identify the customer's issue, search "
                "the knowledge base, attempt first-line resolution, and escalate with a "
                "concise summary when needed."
            ),
            metrics={
                "conversations": 0,
                "conversations_change": 0,
                "success_rate": 0,
                "avg_duration_sec": 0,
                "total_cost": 0,
                "avg_cost": 0,
                "llm_cost": 0,
                "csat": 0,
            },
            setup={
                "voice": True,
                "prompt": True,
                "knowledge": False,
                "tools": False,
                "test": False,
            },
        ),
        Agent(
            id="appointment-reminder-agent",
            name="Appointment Reminder Agent",
            description=(
                "Reminds patients about upcoming appointments and collects confirmations."
            ),
            initials="AR",
            color="blue",
            status="paused",
            updated_at=now - timedelta(days=3),
            voice_id="sable",
            voice_name="Sable",
            llm_provider="Local / vLLM",
            llm_model="Qwen 3 8B",
            language="English (US)",
            temperature=0.4,
            tags=["healthcare", "outbound", "reminders"],
            first_message=(
                "Hi, this is Sable calling from Northside Dental with a quick reminder about "
                "your appointment."
            ),
            system_prompt=(
                "You are Sable, an appointment reminder agent for Northside Dental. Confirm "
                "the appointment, offer to reschedule, and never discuss clinical details."
            ),
            metrics={
                "conversations": 96,
                "conversations_change": -3.1,
                "success_rate": 91,
                "avg_duration_sec": 74,
                "total_cost": 8.64,
                "avg_cost": 0.09,
                "llm_cost": 2.88,
                "csat": 4.8,
            },
            setup={
                "voice": True,
                "prompt": True,
                "knowledge": True,
                "tools": True,
                "test": True,
            },
        ),
    ]

    conversations = [
        Conversation(
            id="conv_8f2a1",
            agent_id="hotel-reservation-agent",
            agent_name="Hotel Reservation Agent",
            user_name="Sarah Mitchell",
            user_email="sarah@example.com",
            channel="Web",
            outcome="Booked",
            sentiment="positive",
            duration_sec=252,
            cost=0.21,
            llm_cost=0.09,
            started_at=now - timedelta(minutes=30),
            summary=(
                "Booked a king room for Oct 30 - Nov 1. Confirmed breakfast and parking, and "
                "sent the confirmation email."
            ),
            tags=["booking", "web", "resolved"],
            score=96,
            transcript=TRANSCRIPT_BOOKING,
            evaluation={"task_completion": 100, "tone": 96, "accuracy": 94},
        ),
        Conversation(
            id="conv_4b7c9",
            agent_id="hotel-reservation-agent",
            agent_name="Hotel Reservation Agent",
            user_name="James Okafor",
            user_email="james.okafor@example.com",
            channel="Phone",
            outcome="Resolved",
            sentiment="positive",
            duration_sec=188,
            cost=0.16,
            llm_cost=0.07,
            started_at=now - timedelta(hours=3),
            summary=(
                "Cancelled an upcoming reservation outside the 48-hour window and confirmed "
                "no fee would be charged."
            ),
            tags=["cancellation", "phone", "resolved"],
            score=92,
            transcript=TRANSCRIPT_CANCELLATION,
            evaluation={"task_completion": 100, "tone": 94, "accuracy": 90},
        ),
        Conversation(
            id="conv_9d3e2",
            agent_id="hotel-reservation-agent",
            agent_name="Hotel Reservation Agent",
            user_name="Priya Raman",
            user_email="priya.r@example.com",
            channel="WhatsApp",
            outcome="Info",
            sentiment="positive",
            duration_sec=96,
            cost=0.08,
            llm_cost=0.03,
            started_at=now - timedelta(hours=5),
            summary=(
                "Answered questions about the pet policy and overnight parking. Guest is still "
                "deciding on dates."
            ),
            tags=["faq", "whatsapp"],
            score=98,
            transcript=[
                {
                    "id": "p1",
                    "role": "user",
                    "text": "Are dogs allowed? And is parking overnight?",
                    "time": "0:00",
                },
                {
                    "id": "p2",
                    "role": "agent",
                    "text": (
                        "Well-behaved dogs under 25 pounds are welcome for $35 per night, and "
                        "overnight parking is $28 with in-and-out access."
                    ),
                    "time": "0:06",
                },
            ],
            evaluation={"task_completion": 100, "tone": 98, "accuracy": 100},
        ),
        Conversation(
            id="conv_2a6f4",
            agent_id="hotel-reservation-agent",
            agent_name="Hotel Reservation Agent",
            user_name="Marcus Chen",
            user_email="marcus.chen@example.com",
            channel="Web",
            outcome="Escalated",
            sentiment="negative",
            duration_sec=331,
            cost=0.27,
            llm_cost=0.11,
            started_at=now - timedelta(hours=18),
            summary=(
                "Guest disputed a billing charge. Warm-transferred to the front desk manager "
                "after confirming the department."
            ),
            tags=["billing", "transfer", "escalated"],
            score=78,
            transcript=TRANSCRIPT_ESCALATION,
            evaluation={"task_completion": 100, "tone": 86, "accuracy": 88},
        ),
        Conversation(
            id="conv_5e9a3",
            agent_id="hotel-reservation-agent",
            agent_name="Hotel Reservation Agent",
            user_name="Noah Williams",
            user_email="noah.w@example.com",
            channel="Web",
            outcome="Abandoned",
            sentiment="neutral",
            duration_sec=41,
            cost=0.03,
            llm_cost=0.01,
            started_at=now - timedelta(hours=26),
            summary=(
                "Guest ended the call after asking about availability in December. No dates "
                "were collected."
            ),
            tags=["abandoned", "web"],
            score=0,
            transcript=[
                {
                    "id": "n1",
                    "role": "agent",
                    "text": "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help?",
                    "time": "0:00",
                },
                {
                    "id": "n2",
                    "role": "user",
                    "text": "Do you have anything in December?",
                    "time": "0:06",
                },
                {
                    "id": "n3",
                    "role": "agent",
                    "text": "We do. Which dates in December are you considering?",
                    "time": "0:10",
                },
                {
                    "id": "n4",
                    "role": "system",
                    "text": "Caller disconnected.",
                    "time": "0:41",
                },
            ],
            evaluation={"task_completion": 40, "tone": 90, "accuracy": 95},
        ),
        Conversation(
            id="conv_1a2b3",
            agent_id="lead-qualification-agent",
            agent_name="Lead Qualification Agent",
            user_name="Maren Alvarez",
            user_email="maren@northstar.io",
            channel="Phone",
            outcome="Demo booked",
            sentiment="positive",
            duration_sec=176,
            cost=0.15,
            llm_cost=0.06,
            started_at=now - timedelta(hours=1),
            summary=(
                "Qualified a 60-seat support team with a Q1 timeline and booked a demo for "
                "Thursday at 10 AM."
            ),
            tags=["sales", "demo", "qualified"],
            score=95,
            transcript=[
                {
                    "id": "l1",
                    "role": "agent",
                    "text": "Hi Maren, this is Atlas from OneOne Labs. Is now still a good time?",
                    "time": "0:00",
                },
                {
                    "id": "l2",
                    "role": "user",
                    "text": "Yes. We're evaluating voice support for our 60-person team.",
                    "time": "0:08",
                },
                {
                    "id": "l3",
                    "role": "agent",
                    "text": (
                        "Great. What does your current call volume look like, and when "
                        "would you want to launch?"
                    ),
                    "time": "0:16",
                },
            ],
            evaluation={"task_completion": 100, "tone": 94, "accuracy": 92},
        ),
        Conversation(
            id="conv_4c5d6",
            agent_id="appointment-reminder-agent",
            agent_name="Appointment Reminder Agent",
            user_name="David Park",
            user_email="david.park@example.com",
            channel="Phone",
            outcome="Confirmed",
            sentiment="positive",
            duration_sec=62,
            cost=0.06,
            llm_cost=0.02,
            started_at=now - timedelta(hours=8),
            summary="Confirmed a cleaning appointment for Nov 3 at 2:30 PM.",
            tags=["reminder", "confirmed"],
            score=99,
            transcript=[
                {
                    "id": "r1",
                    "role": "agent",
                    "text": (
                        "Hi David, this is Sable from Northside Dental with a reminder "
                        "about your cleaning on November 3rd at 2:30 PM."
                    ),
                    "time": "0:00",
                },
                {
                    "id": "r2",
                    "role": "user",
                    "text": "Yes, I'll be there.",
                    "time": "0:14",
                },
            ],
            evaluation={"task_completion": 100, "tone": 98, "accuracy": 100},
        ),
    ]

    session.add_all(agents)
    session.add_all(conversations)
    session.commit()
