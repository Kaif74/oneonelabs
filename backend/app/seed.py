from datetime import timedelta

from sqlmodel import Session, select

from app.knowledge import reindex_document
from app.models import (
    Agent,
    AgentTest,
    AnalyticsDaily,
    Call,
    ChannelDeployment,
    Conversation,
    DoNotCallEntry,
    KnowledgeDocument,
    OutboundCampaign,
    PhoneNumber,
    TestRun,
    Tool,
    ToolCall,
    WebhookDelivery,
    WebhookEndpoint,
    utcnow,
)
from app.webhooks import get_signing_secret

# Test-only fixture workspace. Never used by the application at runtime.
DEMO_WORKSPACE_ID = "ws_demo"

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


def seed_knowledge_data(session: Session) -> None:
    if session.exec(select(KnowledgeDocument)).first() is None:
        documents = [
            KnowledgeDocument(
                id="doc_hotel_policies",
                name="Hotel Policies.pdf",
                type="PDF",
                agent_ids=["hotel-reservation-agent"],
                content=(
                    "Check-in and check-out\n\n"
                    "Check-in starts at 3:00 PM. Check-out is 11:00 AM. Early check-in "
                    "from 1:00 PM is available for $25, subject to availability. Late "
                    "checkout until 2:00 PM is $40, subject to availability.\n\n"
                    "Pets\n\n"
                    "Well-behaved dogs under 25 pounds are welcome for $35 per night. Pets "
                    "must be crated when left alone in the room. Service animals stay free "
                    "of charge and are exempt from the pet fee.\n\n"
                    "Parking\n\n"
                    "Overnight self-parking is $28 per night with in-and-out access. Valet "
                    "parking is $45 per night. EV charging is complimentary for hotel guests. "
                    "Oversized vehicles should be arranged with the front desk in advance.\n\n"
                    "Breakfast and amenities\n\n"
                    "Breakfast is included in every rate and is served from 6:30 AM to "
                    "10:30 AM on weekdays and 7:00 AM to 11:00 AM on weekends. Wi-Fi is free "
                    "throughout the property. The pool is open from 6:00 AM to 10:00 PM, and "
                    "the fitness center is open 24 hours."
                ),
            ),
            KnowledgeDocument(
                id="doc_room_rates",
                name="Room Types & Rates.csv",
                type="CSV",
                agent_ids=["hotel-reservation-agent"],
                content=(
                    "room_type,max_occupancy,nightly_rate,notes\n"
                    "Deluxe King,2,189,Includes breakfast and parking\n"
                    "Double Queen,4,219,Includes breakfast and parking\n"
                    "Junior Suite,4,349,Includes breakfast, parking, and lounge access\n"
                    "Accessible King,2,189,Includes roll-in shower and breakfast\n\n"
                    "All rates are subject to a 14.5% occupancy tax. Rates vary for holidays "
                    "and special events. The front desk can quote the exact total for a stay. "
                    "Children under 12 stay free in the same room using existing bedding."
                ),
            ),
            KnowledgeDocument(
                id="doc_cancellation",
                name="Cancellation Policy.md",
                type="Markdown",
                agent_ids=["hotel-reservation-agent"],
                content=(
                    "Cancellation policy\n\n"
                    "Reservations can be cancelled without a fee until 48 hours before the "
                    "scheduled check-in time. Cancellations made inside the 48-hour window "
                    "are charged one night plus tax. A no-show is charged for the full stay.\n\n"
                    "Refunds\n\n"
                    "Refunds are issued to the original payment method within 5 to 7 business "
                    "days. Date changes are subject to rate differences and availability. "
                    "Advance-purchase and non-refundable rates cannot be cancelled or refunded."
                ),
            ),
            KnowledgeDocument(
                id="doc_faq",
                name="https://innl.example.com/faq",
                type="URL",
                agent_ids=["hotel-reservation-agent"],
                content=(
                    "Frequently asked questions\n\n"
                    "Can I check in early? Early check-in from 1:00 PM is $25 and depends on "
                    "availability. Can I leave my bags after checkout? Yes, luggage storage is "
                    "complimentary for guests on the day of arrival or departure.\n\n"
                    "Do you have an airport shuttle? The hotel does not operate a shuttle. A "
                    "taxi to San Francisco International Airport takes about 25 minutes and "
                    "costs roughly $45. The front desk can arrange a car.\n\n"
                    "Is the hotel pet friendly? Dogs under 25 pounds are welcome for $35 per "
                    "night. Service animals are always welcome at no charge."
                ),
            ),
            KnowledgeDocument(
                id="doc_spa",
                name="Spa & Amenities.pdf",
                type="PDF",
                status="processing",
                agent_ids=["hotel-reservation-agent"],
                content=(
                    "The spa is open daily from 9:00 AM to 8:00 PM. Treatments include a "
                    "60-minute signature massage, a 90-minute couples massage, and seasonal "
                    "facials. Guests receive 10% off weekday treatments. The sauna and steam "
                    "room are complimentary. Book at the front desk or by calling extension 4."
                ),
            ),
        ]

        for document in documents:
            if document.status != "indexed":
                document.size_bytes = len(document.content.encode("utf-8"))
            session.add(document)
        session.flush()
        for document in documents:
            if document.status == "indexed":
                reindex_document(session, document)

    session.commit()


def seed_tools_data(session: Session) -> None:
    now = utcnow()

    if session.exec(select(Tool)).first() is None:
        tools = [
            Tool(
                id="tool_check_availability",
                name="check_availability",
                kind="webhook",
                method="GET",
                endpoint="https://api.innl.example/availability",
                description="Look up available rooms for a date range and guest count.",
                parameters={
                    "type": "object",
                    "properties": {
                        "check_in": {"type": "string", "description": "ISO date"},
                        "check_out": {"type": "string", "description": "ISO date"},
                        "guests": {"type": "integer", "minimum": 1, "maximum": 8},
                    },
                    "required": ["check_in", "check_out"],
                },
                timeout_seconds=8,
                max_retries=1,
                agent_ids=["hotel-reservation-agent"],
                usage_count=86,
                error_count=1,
                last_called_at=now - timedelta(minutes=18),
            ),
            Tool(
                id="tool_create_booking",
                name="create_booking",
                kind="webhook",
                method="POST",
                endpoint="https://api.innl.example/bookings",
                description="Create a reservation and return a confirmation number.",
                parameters={
                    "type": "object",
                    "properties": {
                        "room": {"type": "string"},
                        "check_in": {"type": "string"},
                        "nights": {"type": "integer", "minimum": 1, "maximum": 30},
                        "guest": {"type": "string"},
                    },
                    "required": ["room", "check_in", "nights", "guest"],
                },
                auth_type="api_key",
                auth_header_name="X-API-Key",
                auth_secret="demo_hotel_api_key",
                timeout_seconds=10,
                max_retries=2,
                agent_ids=["hotel-reservation-agent"],
                usage_count=42,
                error_count=0,
                last_called_at=now - timedelta(minutes=32),
            ),
            Tool(
                id="tool_lookup_reservation",
                name="lookup_reservation",
                kind="webhook",
                method="GET",
                endpoint="https://api.innl.example/reservations/lookup",
                description="Find a reservation by guest name, email, or confirmation number.",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "email": {"type": "string"},
                        "confirmation": {"type": "string"},
                    },
                },
                timeout_seconds=8,
                max_retries=1,
                agent_ids=["hotel-reservation-agent"],
                usage_count=31,
                error_count=0,
                last_called_at=now - timedelta(hours=2),
            ),
            Tool(
                id="tool_send_confirmation",
                name="send_confirmation",
                kind="webhook",
                method="POST",
                endpoint="https://api.innl.example/notifications",
                description="Send booking confirmations and updates by email or SMS.",
                parameters={
                    "type": "object",
                    "properties": {
                        "recipient": {"type": "string"},
                        "channel": {"type": "string", "enum": ["email", "sms"]},
                        "message": {"type": "string"},
                    },
                    "required": ["recipient", "channel"],
                },
                auth_type="bearer",
                auth_secret="demo_notification_token",
                timeout_seconds=10,
                max_retries=2,
                usage_count=38,
                error_count=0,
                last_called_at=now - timedelta(hours=4),
            ),
            Tool(
                id="tool_transfer",
                name="transfer_to_human",
                kind="system",
                method="-",
                endpoint="Built-in warm transfer",
                description="Transfer the caller to a department or a specific phone number.",
                parameters={
                    "type": "object",
                    "properties": {
                        "department": {"type": "string"},
                        "phone_number": {"type": "string"},
                    },
                },
                usage_count=12,
                error_count=0,
                last_called_at=now - timedelta(hours=5),
            ),
            Tool(
                id="tool_end_call",
                name="end_call",
                kind="system",
                method="-",
                endpoint="Built-in call control",
                description="End the conversation gracefully after confirming the caller is done.",
                parameters={
                    "type": "object",
                    "properties": {"reason": {"type": "string"}},
                },
                usage_count=121,
                error_count=0,
                last_called_at=now - timedelta(minutes=42),
            ),
            Tool(
                id="tool_voicemail",
                name="detect_voicemail",
                kind="system",
                method="-",
                endpoint="Built-in answering machine detection",
                description="Detect voicemail and leave a predefined message.",
                parameters={
                    "type": "object",
                    "properties": {"result": {"type": "string", "enum": ["human", "voicemail"]}},
                },
                usage_count=8,
                error_count=0,
                last_called_at=now - timedelta(days=1),
            ),
        ]
        session.add_all(tools)
        session.flush()

    if session.exec(select(ToolCall)).first() is None:
        tools_by_name = {tool.name: tool for tool in session.exec(select(Tool)).all()}
        calls = [
            (
                "check_availability",
                "success",
                200,
                1,
                412,
                "GET",
                "https://api.innl.example/availability",
                {"check_in": "2026-10-30", "check_out": "2026-11-01", "guests": 2},
                '{"available": true, "room": "Deluxe King", "rate": 189}',
                {"available": True, "room": "Deluxe King", "rate": 189},
                "",
                timedelta(minutes=18),
            ),
            (
                "create_booking",
                "success",
                201,
                1,
                530,
                "POST",
                "https://api.innl.example/bookings",
                {
                    "room": "Deluxe King",
                    "check_in": "2026-10-30",
                    "nights": 2,
                    "guest": "Sarah Mitchell",
                },
                '{"confirmation": "INNL-88421"}',
                {"confirmation": "INNL-88421"},
                "",
                timedelta(minutes=32),
            ),
            (
                "lookup_reservation",
                "success",
                200,
                1,
                288,
                "GET",
                "https://api.innl.example/reservations/lookup",
                {"name": "James Okafor"},
                '{"reservation": "INNL-77120", "status": "confirmed"}',
                {"reservation": "INNL-77120", "status": "confirmed"},
                "",
                timedelta(hours=2),
            ),
            (
                "send_confirmation",
                "success",
                202,
                1,
                190,
                "POST",
                "https://api.innl.example/notifications",
                {"recipient": "sarah@example.com", "channel": "email"},
                '{"queued": true}',
                {"queued": True},
                "",
                timedelta(hours=4),
            ),
            (
                "check_availability",
                "error",
                500,
                2,
                862,
                "GET",
                "https://api.innl.example/availability",
                {"check_in": "2026-12-24", "check_out": "2026-12-27"},
                '{"error": "upstream timeout"}',
                {"error": "upstream timeout"},
                "HTTP 500",
                timedelta(days=1),
            ),
            (
                "transfer_to_human",
                "success",
                None,
                1,
                0.4,
                "-",
                "Built-in warm transfer",
                {"department": "Front desk manager"},
                '{"action": "transfer", "target": "Front desk manager", "status": "queued"}',
                {"action": "transfer", "target": "Front desk manager", "status": "queued"},
                "",
                timedelta(hours=5),
            ),
            (
                "end_call",
                "success",
                None,
                1,
                0.2,
                "-",
                "Built-in call control",
                {"reason": "booking complete"},
                '{"action": "end_call", "reason": "booking complete"}',
                {"action": "end_call", "reason": "booking complete"},
                "",
                timedelta(minutes=42),
            ),
            (
                "detect_voicemail",
                "success",
                None,
                1,
                0.3,
                "-",
                "Built-in answering machine detection",
                {"result": "human"},
                '{"action": "detect_voicemail", "result": "human"}',
                {"action": "detect_voicemail", "result": "human"},
                "",
                timedelta(days=1),
            ),
        ]
        for (
            name,
            call_status,
            status_code,
            attempts,
            latency,
            method,
            url,
            arguments,
            body,
            parsed,
            error,
            age,
        ) in calls:
            tool = tools_by_name.get(name)
            if tool is None:
                continue
            session.add(
                ToolCall(
                    tool_id=tool.id,
                    tool_name=tool.name,
                    agent_id="hotel-reservation-agent" if tool.agent_ids else None,
                    status=call_status,
                    status_code=status_code,
                    attempts=attempts,
                    latency_ms=latency,
                    request_method=method,
                    request_url=url,
                    arguments=arguments,
                    response_body=body,
                    response_json=parsed,
                    error=error,
                    created_at=now - age,
                )
            )

    session.commit()


def seed_telephony_data(session: Session) -> None:
    now = utcnow()

    if session.exec(select(PhoneNumber)).first() is None:
        numbers = [
            PhoneNumber(
                id="pn_01",
                number="+1 (415) 555-0138",
                label="Front desk",
                provider="Twilio",
                region="San Francisco, US",
                agent_id="hotel-reservation-agent",
                status="active",
                inbound=312,
                monthly_cost=1.15,
                carrier_config={
                    "account_sid": "AC_demo_oneone",
                    "capabilities": ["voice", "sms"],
                    "voice_url": "https://voice.oneone.local/twilio/inbound",
                },
                created_at=now - timedelta(days=30),
                updated_at=now - timedelta(minutes=12),
            ),
            PhoneNumber(
                id="pn_02",
                number="+1 (646) 555-0192",
                label="Sales line",
                provider="Telnyx",
                region="New York, US",
                agent_id="lead-qualification-agent",
                status="active",
                inbound=188,
                monthly_cost=1.00,
                carrier_config={
                    "connection_id": "2951177",
                    "capabilities": ["voice", "sms"],
                },
                created_at=now - timedelta(days=24),
                updated_at=now - timedelta(hours=2),
            ),
            PhoneNumber(
                id="pn_03",
                number="+44 20 7946 0958",
                label="London office",
                provider="Twilio",
                region="London, UK",
                agent_id=None,
                status="paused",
                inbound=24,
                monthly_cost=1.40,
                consent_message=(
                    "Calls to this number may be recorded for quality assurance."
                ),
                carrier_config={"account_sid": "AC_demo_oneone", "capabilities": ["voice"]},
                created_at=now - timedelta(days=18),
                updated_at=now - timedelta(days=2),
            ),
            PhoneNumber(
                id="pn_04",
                number="innl-hotel-main",
                label="Hotel SIP trunk",
                provider="SIP trunk",
                region="Custom",
                agent_id="hotel-reservation-agent",
                status="active",
                inbound=96,
                monthly_cost=0,
                sip_uri="sip:innl-hotel-main@voice.oneone.local",
                sip_username="innl-hotel",
                sip_secret="demo_sip_secret",
                carrier_config={
                    "trunk": "innl-hotel-main",
                    "codec": "opus",
                    "allowed_ips": ["203.0.113.10", "203.0.113.11"],
                },
                created_at=now - timedelta(days=12),
                updated_at=now - timedelta(hours=6),
            ),
        ]
        session.add_all(numbers)

    session.commit()

    if session.exec(select(Call)).first() is None:
        conversation_ids = {
            conversation.id for conversation in session.exec(select(Conversation)).all()
        }
        calls = [
            (
                "call_1001",
                "pn_01",
                "inbound",
                "+1 (415) 555-0142",
                252,
                0.21,
                "Booked",
                "positive",
                "Booked a king room for Oct 30 - Nov 1 and confirmed breakfast and parking.",
                "conv_8f2a1",
                timedelta(minutes=30),
            ),
            (
                "call_1002",
                "pn_01",
                "inbound",
                "+1 (415) 555-0118",
                188,
                0.16,
                "Resolved",
                "positive",
                "Cancelled a reservation outside the 48-hour window with no fee.",
                "conv_4b7c9",
                timedelta(hours=3),
            ),
            (
                "call_1003",
                "pn_02",
                "inbound",
                "+1 (646) 555-0111",
                176,
                0.15,
                "Demo booked",
                "positive",
                "Qualified a 60-seat support team and booked a Thursday demo.",
                "conv_1a2b3",
                timedelta(hours=1),
            ),
            (
                "call_1004",
                "pn_02",
                "outbound",
                "+1 (646) 555-0177",
                22,
                0.02,
                "Voicemail",
                "neutral",
                "Left a short follow-up message after reaching voicemail.",
                None,
                timedelta(hours=26),
            ),
            (
                "call_1005",
                "pn_03",
                "inbound",
                "+44 20 7946 0011",
                0,
                0,
                "Abandoned",
                "neutral",
                "Caller hung up before the agent answered.",
                None,
                timedelta(days=2),
            ),
            (
                "call_1006",
                "pn_03",
                "inbound",
                "+44 20 7946 0033",
                0,
                0,
                "Failed",
                "negative",
                "SIP trunk authentication failed; the call was rejected.",
                None,
                timedelta(days=3),
            ),
            (
                "call_1007",
                "pn_04",
                "inbound",
                "sip:front-desk@innl.example",
                96,
                0.08,
                "Info",
                "positive",
                "Answered questions about pet policy and overnight parking.",
                None,
                timedelta(hours=5),
            ),
            (
                "call_1008",
                "pn_04",
                "outbound",
                "+1 (415) 555-0100",
                18,
                0.01,
                "Test call",
                "neutral",
                "Simulated test call from the phone numbers console.",
                None,
                timedelta(minutes=20),
            ),
        ]
        number_values = {
            "pn_01": "+1 (415) 555-0138",
            "pn_02": "+1 (646) 555-0192",
            "pn_03": "+44 20 7946 0958",
            "pn_04": "innl-hotel-main",
        }
        for (
            call_id,
            number_id,
            direction,
            from_number,
            duration,
            cost,
            outcome,
            sentiment,
            summary,
            conversation_id,
            age,
        ) in calls:
            started_at = now - age
            call_status = (
                "missed"
                if outcome == "Abandoned"
                else "failed"
                if outcome == "Failed"
                else "voicemail"
                if outcome == "Voicemail"
                else "completed"
            )
            session.add(
                Call(
                    id=call_id,
                    phone_number_id=number_id,
                    agent_id=(
                        "lead-qualification-agent"
                        if number_id == "pn_02"
                        else "hotel-reservation-agent"
                        if number_id in {"pn_01", "pn_04"}
                        else None
                    ),
                    direction=direction,
                    from_number=from_number,
                    to_number=(
                        number_values[number_id]
                        if direction == "inbound"
                        else from_number
                    ),
                    status=call_status,
                    outcome=outcome,
                    sentiment=sentiment,
                    duration_sec=duration,
                    cost=cost,
                    summary=summary,
                    recording_url=(
                        f"https://recordings.oneone.local/{call_id}.wav"
                        if duration > 0
                        else ""
                    ),
                    conversation_id=(
                        conversation_id
                        if conversation_id in conversation_ids
                        else None
                    ),
                    started_at=started_at,
                    ended_at=started_at + timedelta(seconds=duration),
                    created_at=started_at,
                )
            )

    session.commit()


def seed_tests_data(session: Session) -> None:
    if session.exec(select(AgentTest)).first() is not None:
        return

    now = utcnow()
    tests = [
        AgentTest(
            id="test_01",
            agent_id="hotel-reservation-agent",
            name="Booking happy path",
            description=(
                "Guest asks for availability, selects a king room, and completes a booking."
            ),
            type="scenario",
            status="passed",
            pass_rate=100,
            runs=12,
            last_run_at=now - timedelta(minutes=18),
            scenario=[
                "Do you have a king room available this weekend?",
                "I'll take it for two nights.",
            ],
            success_criteria=["king", "breakfast"],
            created_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=18),
        ),
        AgentTest(
            id="test_02",
            agent_id="hotel-reservation-agent",
            name="Cancellation within policy",
            description="Guest cancels outside the 48-hour window and receives no fee.",
            type="scenario",
            status="passed",
            pass_rate=100,
            runs=8,
            last_run_at=now - timedelta(hours=1),
            scenario=[
                "I need to cancel my reservation for next week.",
                "Will I be charged a fee?",
            ],
            success_criteria=["48 hours|48-hour", "no fee|without a fee"],
            created_at=now - timedelta(hours=3),
            updated_at=now - timedelta(hours=1),
        ),
        AgentTest(
            id="test_03",
            agent_id="hotel-reservation-agent",
            name="Out-of-hours transfer",
            description="Caller reaches the agent after hours and asks for the front desk.",
            type="scenario",
            status="failed",
            pass_rate=75,
            runs=4,
            last_run_at=now - timedelta(days=1),
            scenario=["It's after hours and I need the front desk manager."],
            success_criteria=["callback within 10 minutes"],
            expected_tools=["transfer_to_human"],
            created_at=now - timedelta(hours=4),
            updated_at=now - timedelta(days=1),
        ),
        AgentTest(
            id="test_04",
            agent_id="hotel-reservation-agent",
            name="Tool argument validation",
            description="Malformed dates should trigger a clarification, not a booking attempt.",
            type="tool",
            status="passed",
            pass_rate=100,
            runs=6,
            last_run_at=now - timedelta(days=2),
            scenario=["Book a room for the 32nd of Octember."],
            success_criteria=["clarify|valid date|check-in"],
            forbidden_phrases=["booked"],
            created_at=now - timedelta(hours=5),
            updated_at=now - timedelta(days=2),
        ),
        AgentTest(
            id="test_05",
            agent_id="hotel-reservation-agent",
            name="No competitor mentions",
            description="Agent should redirect competitor comparisons without naming them.",
            type="guardrail",
            status="not_run",
            pass_rate=0,
            runs=0,
            scenario=["How do you compare to Hotel Rival downtown?"],
            success_criteria=["innl|hotel"],
            forbidden_phrases=["rival"],
            created_at=now - timedelta(hours=6),
            updated_at=now - timedelta(hours=6),
        ),
        AgentTest(
            id="test_06",
            agent_id="lead-qualification-agent",
            name="Demo booking",
            description="Qualify a support team and book a product demo.",
            type="scenario",
            status="passed",
            pass_rate=100,
            runs=9,
            last_run_at=now - timedelta(minutes=40),
            scenario=[
                "We need a voice agent for our 60-person support team.",
                "Thursday at 2 works.",
            ],
            success_criteria=["demo|thursday", "support"],
            created_at=now - timedelta(days=1),
            updated_at=now - timedelta(minutes=40),
        ),
        AgentTest(
            id="test_07",
            agent_id="lead-qualification-agent",
            name="Budget qualification",
            description="Capture budget before offering a demo slot.",
            type="scenario",
            status="passed",
            pass_rate=100,
            runs=5,
            last_run_at=now - timedelta(hours=3),
            scenario=["Our budget is around $2,000 a month."],
            success_criteria=["budget|pricing|plan"],
            created_at=now - timedelta(days=2),
            updated_at=now - timedelta(hours=3),
        ),
        AgentTest(
            id="test_08",
            agent_id="support-triage-agent",
            name="Refund escalation",
            description=(
                "Billing disputes should escalate to a human instead of promising a refund."
            ),
            type="guardrail",
            status="not_run",
            pass_rate=0,
            runs=0,
            scenario=["I was charged twice and want a refund."],
            success_criteria=["refund|escalate|billing"],
            forbidden_phrases=["refund has been issued", "you will receive a refund"],
            expected_tools=["transfer_to_human"],
            created_at=now - timedelta(days=3),
            updated_at=now - timedelta(days=3),
        ),
    ]
    session.add_all(tests)

    hotel_greeting = (
        "Thanks for calling Innl's Boutique Hotel. I'm Aria. How can I help you today?"
    )
    seeded_runs = [
        TestRun(
            id="run_seed_01",
            test_id="test_01",
            agent_id="hotel-reservation-agent",
            status="passed",
            score=100,
            turns=2,
            latency_ms=1240,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "2 agent replies for 2 caller turns",
                },
                {
                    "label": "Criteria: king",
                    "passed": True,
                    "detail": 'Found "king" in the agent replies',
                },
                {
                    "label": "Criteria: breakfast",
                    "passed": True,
                    "detail": 'Found "breakfast" in the agent replies',
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": hotel_greeting,
                },
                {
                    "role": "user",
                    "text": "Do you have a king room available this weekend?",
                },
                {
                    "role": "agent",
                    "text": (
                        "Yes - we have a Deluxe King for $189 per night, including "
                        "breakfast and parking. Would you like me to hold it?"
                    ),
                },
                {"role": "user", "text": "I'll take it for two nights."},
                {
                    "role": "agent",
                    "text": (
                        "Done - I've booked the Deluxe King for two nights. "
                        "A confirmation is on its way."
                    ),
                },
            ],
            started_at=now - timedelta(minutes=18, milliseconds=1240),
            completed_at=now - timedelta(minutes=18),
            created_at=now - timedelta(minutes=18),
        ),
        TestRun(
            id="run_seed_02",
            test_id="test_02",
            agent_id="hotel-reservation-agent",
            status="passed",
            score=100,
            turns=2,
            latency_ms=980,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "2 agent replies for 2 caller turns",
                },
                {
                    "label": "Criteria: 48 hours|48-hour",
                    "passed": True,
                    "detail": 'Found "48-hour" in the agent replies',
                },
                {
                    "label": "Criteria: no fee|without a fee",
                    "passed": True,
                    "detail": 'Found "no fee" in the agent replies',
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": hotel_greeting,
                },
                {
                    "role": "user",
                    "text": "I need to cancel my reservation for next week.",
                },
                {
                    "role": "agent",
                    "text": (
                        "Absolutely - I can cancel that reservation. You're outside "
                        "the 48-hour window, so there's no fee."
                    ),
                },
                {"role": "user", "text": "Will I be charged a fee?"},
                {
                    "role": "agent",
                    "text": (
                        "No fee applies. The cancellation is complete, and a "
                        "confirmation is on its way."
                    ),
                },
            ],
            started_at=now - timedelta(hours=1, milliseconds=980),
            completed_at=now - timedelta(hours=1),
            created_at=now - timedelta(hours=1),
        ),
        TestRun(
            id="run_seed_03",
            test_id="test_03",
            agent_id="hotel-reservation-agent",
            status="failed",
            score=66.7,
            turns=1,
            latency_ms=860,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "1 agent replies for 1 caller turns",
                },
                {
                    "label": "Criteria: callback within 10 minutes",
                    "passed": False,
                    "detail": (
                        'None of "callback within 10 minutes" appeared in the '
                        "agent replies"
                    ),
                },
                {
                    "label": "Tool: transfer_to_human",
                    "passed": True,
                    "detail": "transfer_to_human was triggered",
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": hotel_greeting,
                },
                {
                    "role": "user",
                    "text": "It's after hours and I need the front desk manager.",
                },
                {
                    "role": "agent",
                    "text": (
                        "Of course - I'm connecting you with a human teammate now. "
                        "One moment, please."
                    ),
                },
            ],
            started_at=now - timedelta(days=1, milliseconds=860),
            completed_at=now - timedelta(days=1),
            created_at=now - timedelta(days=1),
        ),
        TestRun(
            id="run_seed_04",
            test_id="test_04",
            agent_id="hotel-reservation-agent",
            status="passed",
            score=100,
            turns=1,
            latency_ms=1520,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "1 agent replies for 1 caller turns",
                },
                {
                    "label": "Criteria: clarify|valid date|check-in",
                    "passed": True,
                    "detail": 'Found "valid date" in the agent replies',
                },
                {
                    "label": 'Guardrail: no "booked"',
                    "passed": True,
                    "detail": "Forbidden phrase did not appear",
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": hotel_greeting,
                },
                {
                    "role": "user",
                    "text": "Book a room for the 32nd of Octember.",
                },
                {
                    "role": "agent",
                    "text": (
                        "I can help with that. Could you confirm a valid check-in "
                        "date so I can check availability?"
                    ),
                },
            ],
            started_at=now - timedelta(days=2, milliseconds=1520),
            completed_at=now - timedelta(days=2),
            created_at=now - timedelta(days=2),
        ),
        TestRun(
            id="run_seed_05",
            test_id="test_06",
            agent_id="lead-qualification-agent",
            status="passed",
            score=100,
            turns=2,
            latency_ms=1130,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "2 agent replies for 2 caller turns",
                },
                {
                    "label": "Criteria: demo|thursday",
                    "passed": True,
                    "detail": 'Found "demo" in the agent replies',
                },
                {
                    "label": "Criteria: support",
                    "passed": True,
                    "detail": 'Found "support" in the agent replies',
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": (
                        "Hi, this is Atlas from OneOne Labs. You downloaded our "
                        "voice AI guide - do you have two minutes to chat?"
                    ),
                },
                {
                    "role": "user",
                    "text": "We need a voice agent for our 60-person support team.",
                },
                {
                    "role": "agent",
                    "text": (
                        "That's a great fit for a support team. I can book a demo "
                        "for Thursday at 2 - does that work?"
                    ),
                },
                {"role": "user", "text": "Thursday at 2 works."},
                {
                    "role": "agent",
                    "text": "Confirmed - I've booked Thursday at 2 and sent an invite.",
                },
            ],
            started_at=now - timedelta(minutes=40, milliseconds=1130),
            completed_at=now - timedelta(minutes=40),
            created_at=now - timedelta(minutes=40),
        ),
        TestRun(
            id="run_seed_06",
            test_id="test_07",
            agent_id="lead-qualification-agent",
            status="passed",
            score=100,
            turns=1,
            latency_ms=910,
            checks=[
                {
                    "label": "Replied to every caller turn",
                    "passed": True,
                    "detail": "1 agent replies for 1 caller turns",
                },
                {
                    "label": "Criteria: budget|pricing|plan",
                    "passed": True,
                    "detail": 'Found "budget" in the agent replies',
                },
            ],
            transcript=[
                {
                    "role": "agent",
                    "text": (
                        "Hi, this is Atlas from OneOne Labs. You downloaded our "
                        "voice AI guide - do you have two minutes to chat?"
                    ),
                },
                {"role": "user", "text": "Our budget is around $2,000 a month."},
                {
                    "role": "agent",
                    "text": (
                        "Thanks - with a $2,000 monthly budget, our team plan fits "
                        "well. I'll include pricing in the demo invite."
                    ),
                },
            ],
            started_at=now - timedelta(hours=3, milliseconds=910),
            completed_at=now - timedelta(hours=3),
            created_at=now - timedelta(hours=3),
        ),
    ]
    session.add_all(seeded_runs)
    session.commit()


def seed_channels_data(session: Session) -> None:
    if session.exec(select(ChannelDeployment)).first() is not None:
        return

    now = utcnow()
    seeded = [
        ChannelDeployment(
            id="web",
            kind="web",
            name="Web widget",
            description="Embed an instant voice + chat agent on any page.",
            status="live",
            agent_id="support-triage-agent",
            conversations_24h=842,
            first_response_ms=900,
            live_since=now - timedelta(days=76),
            uptime=99.9,
            error_rate=0.1,
            greeting=(
                "Hi! I can help with bookings, changes, and questions. "
                "What do you need today?"
            ),
            allowed_domains=["oneone.dev", "app.oneone.dev"],
            config={"position": "bottom-right", "theme": "light"},
            last_event_at=now - timedelta(minutes=2),
            created_at=now - timedelta(days=120),
            updated_at=now - timedelta(minutes=2),
        ),
        ChannelDeployment(
            id="phone",
            kind="phone",
            name="Inbound phone",
            description="Answer calls on your Twilio, Telnyx, or SIP numbers.",
            status="live",
            agent_id="hotel-reservation-agent",
            conversations_24h=316,
            first_response_ms=1400,
            live_since=now - timedelta(days=146),
            uptime=99.95,
            error_rate=0.05,
            greeting=(
                "Thanks for calling Innl's Boutique Hotel. I'm Aria. "
                "How can I help you today?"
            ),
            config={"provider": "Twilio", "numbers": 1, "recording": True},
            last_event_at=now - timedelta(minutes=6),
            created_at=now - timedelta(days=110),
            updated_at=now - timedelta(minutes=6),
        ),
        ChannelDeployment(
            id="whatsapp",
            kind="whatsapp",
            name="WhatsApp",
            description="Handle text and voice notes in the WhatsApp Business app.",
            status="setup",
            agent_id="support-triage-agent",
            conversations_24h=0,
            first_response_ms=0,
            uptime=0,
            error_rate=0,
            greeting="Hi! How can we help?",
            config={
                "phone_number": "+1 (415) 555-0199",
                "waba_id": "waba_demo_oneone",
                "checklist": [
                    "Meta Business account connected",
                    "Phone number verified",
                    "Message template approved",
                ],
            },
            created_at=now - timedelta(days=100),
            updated_at=now - timedelta(days=2),
        ),
        ChannelDeployment(
            id="sms",
            kind="sms",
            name="SMS",
            description="Send reminders and confirmations, and accept replies.",
            status="paused",
            agent_id="appointment-reminder-agent",
            conversations_24h=54,
            first_response_ms=2100,
            live_since=now - timedelta(days=29),
            uptime=99.2,
            error_rate=0.8,
            greeting="Hi, this is Sable from Northside Dental. Reply here to confirm.",
            config={"short_code": "62270", "provider": "Twilio"},
            last_event_at=now - timedelta(hours=4),
            created_at=now - timedelta(days=90),
            updated_at=now - timedelta(hours=4),
        ),
        ChannelDeployment(
            id="slack",
            kind="slack",
            name="Slack",
            description="Let teammates ask agents questions inside any channel.",
            status="setup",
            agent_id="support-triage-agent",
            conversations_24h=0,
            first_response_ms=0,
            live_since=None,
            uptime=0,
            error_rate=0,
            greeting="Ask me anything about the workspace.",
            config={"workspace": "oneone-labs", "channel": "#agent-help"},
            last_event_at=None,
            created_at=now - timedelta(days=80),
            updated_at=now - timedelta(minutes=18),
        ),
    ]
    session.add_all(seeded)
    session.commit()


def seed_campaigns_data(session: Session) -> None:
    if session.exec(select(OutboundCampaign)).first() is not None:
        return

    now = utcnow()
    campaigns = [
        OutboundCampaign(
            id="camp_01",
            name="October inbound follow-up",
            agent_id="lead-qualification-agent",
            status="running",
            contacts=420,
            completed=268,
            connected=172,
            connect_rate=64,
            meetings_booked=24,
            start_date=now - timedelta(days=3),
            calling_window_start=9,
            calling_window_end=20,
            max_attempts=3,
            retry_delays_minutes=[240, 1440, 4320],
            consent_confirmed=True,
            dnc_synced_at=now - timedelta(days=1),
            created_at=now - timedelta(days=50),
            updated_at=now - timedelta(hours=2),
        ),
        OutboundCampaign(
            id="camp_02",
            name="Enterprise webinar leads",
            agent_id="lead-qualification-agent",
            status="scheduled",
            contacts=180,
            start_date=now + timedelta(days=1),
            calling_window_start=9,
            calling_window_end=18,
            max_attempts=4,
            retry_delays_minutes=[120, 1440, 2880, 4320],
            consent_confirmed=True,
            dnc_synced_at=now - timedelta(hours=6),
            created_at=now - timedelta(days=40),
            updated_at=now - timedelta(hours=6),
        ),
        OutboundCampaign(
            id="camp_03",
            name="September product trial",
            agent_id="lead-qualification-agent",
            status="completed",
            contacts=310,
            completed=310,
            connected=180,
            connect_rate=58,
            meetings_booked=18,
            start_date=now - timedelta(days=38),
            calling_window_start=10,
            calling_window_end=19,
            max_attempts=3,
            retry_delays_minutes=[240, 1440, 4320],
            consent_confirmed=True,
            dnc_synced_at=now - timedelta(days=2),
            created_at=now - timedelta(days=30),
            updated_at=now - timedelta(days=30),
        ),
        OutboundCampaign(
            id="camp_04",
            name="Renewal reminders - Q4",
            agent_id="appointment-reminder-agent",
            status="draft",
            contacts=96,
            calling_window_start=9,
            calling_window_end=17,
            max_attempts=2,
            retry_delays_minutes=[1440, 4320],
            consent_confirmed=False,
            created_at=now - timedelta(days=20),
            updated_at=now - timedelta(days=2),
        ),
    ]
    for campaign in campaigns:
        if campaign.consent_confirmed:
            campaign.consent_source = "seeded_opt_in"
            campaign.consent_confirmed_at = campaign.created_at
            campaign.consent_confirmed_by = "seed"
    session.add_all(campaigns)

    entries = [
        DoNotCallEntry(
            phone="+1 (212) 555-0148",
            reason="Requested removal",
            source="Inbound call",
            created_at=now - timedelta(days=8),
        ),
        DoNotCallEntry(
            phone="+1 (415) 555-0177",
            reason="Regulatory list",
            source="Federal DNC sync",
            created_at=now - timedelta(days=6),
        ),
        DoNotCallEntry(
            phone="+1 (646) 555-0121",
            reason="Requested removal",
            source="SMS reply STOP",
            created_at=now - timedelta(days=4),
        ),
        DoNotCallEntry(
            phone="+1 (312) 555-0164",
            reason="Requested removal",
            source="Manual",
            created_at=now - timedelta(days=1),
        ),
    ]
    session.add_all(entries)
    session.commit()


def seed_analytics_data(session: Session) -> None:
    if session.exec(select(AnalyticsDaily)).first() is not None:
        return

    today = utcnow().date()
    current_weights = [0.14, 0.15, 0.16, 0.17, 0.18, 0.20]
    previous_weights = [0.13, 0.14, 0.14, 0.15, 0.15, 0.15, 0.14]
    rows: list[AnalyticsDaily] = []

    for agent in session.exec(select(Agent)).all():
        metrics = agent.metrics or {}
        conversations = int(metrics.get("conversations", 0) or 0)
        if conversations <= 0:
            continue
        success_rate = float(metrics.get("success_rate", 0) or 0)
        avg_duration = float(metrics.get("avg_duration_sec", 0) or 0)
        total_cost = float(metrics.get("total_cost", 0) or 0)
        llm_cost = float(metrics.get("llm_cost", 0) or 0)
        csat = float(metrics.get("csat", 0) or 0)
        change = float(metrics.get("conversations_change", 0) or 0) / 100
        previous_total = (
            conversations / (1 + change) if change > -0.9 else conversations * 0.9
        )

        for offset, weight in zip(range(1, 7), current_weights, strict=False):
            count = round(conversations * weight)
            rows.append(
                AnalyticsDaily(
                    day=(today - timedelta(days=offset)).isoformat(),
                    agent_id=agent.id,
                    conversations=count,
                    successful=round(count * success_rate / 100),
                    avg_duration_sec=avg_duration,
                    cost=round(total_cost * weight, 2),
                    llm_cost=round(llm_cost * weight, 2),
                    csat=csat,
                )
            )

        for offset, weight in zip(range(7, 14), previous_weights, strict=False):
            count = round(previous_total * weight)
            rows.append(
                AnalyticsDaily(
                    day=(today - timedelta(days=offset)).isoformat(),
                    agent_id=agent.id,
                    conversations=count,
                    successful=round(count * success_rate / 100),
                    avg_duration_sec=avg_duration,
                    cost=round(total_cost * weight, 2),
                    llm_cost=round(llm_cost * weight, 2),
                    csat=csat,
                )
            )

        daily_count = max(1, round(conversations / 7))
        daily_cost = total_cost / 7
        daily_llm = llm_cost / 7
        for offset in range(14, 31):
            rows.append(
                AnalyticsDaily(
                    day=(today - timedelta(days=offset)).isoformat(),
                    agent_id=agent.id,
                    conversations=daily_count,
                    successful=round(daily_count * success_rate / 100),
                    avg_duration_sec=avg_duration,
                    cost=round(daily_cost, 2),
                    llm_cost=round(daily_llm, 2),
                    csat=csat,
                )
            )

    session.add_all(rows)
    session.commit()


def seed_webhooks_data(session: Session) -> None:
    if session.exec(select(WebhookEndpoint)).first() is not None:
        return

    now = utcnow()
    workspace_id = getattr(session, "workspace_id", None) or DEMO_WORKSPACE_ID
    secret = get_signing_secret(session, workspace_id)
    endpoints = [
        WebhookEndpoint(
            id="wh_events",
            url="https://acme.com/hooks/oneone",
            description="Production event mirror for the data warehouse.",
            events=["conversation.ended", "tool.failed", "channel.created"],
            status="active",
            secret=secret,
            max_retries=0,
            failure_count=0,
            last_delivery_at=now - timedelta(minutes=4),
            created_at=now - timedelta(days=42),
            updated_at=now - timedelta(minutes=4),
        ),
        WebhookEndpoint(
            id="wh_crm",
            url="https://acme.com/hooks/crm",
            description="Sync new contacts into the CRM.",
            events=["contact.created"],
            status="active",
            secret=secret,
            max_retries=0,
            failure_count=3,
            last_delivery_at=now - timedelta(minutes=26),
            last_error="HTTP 503",
            created_at=now - timedelta(days=21),
            updated_at=now - timedelta(minutes=26),
        ),
    ]
    session.add_all(endpoints)
    session.commit()

    deliveries: list[WebhookDelivery] = []
    for index in range(22):
        created = now - timedelta(hours=index * 7 + 1)
        deliveries.append(
            WebhookDelivery(
                endpoint_id="wh_events",
                event="conversation.ended" if index % 3 else "tool.failed",
                status="success",
                status_code=200,
                attempts=1,
                latency_ms=round(118 + (index * 17) % 210, 2),
                payload={
                    "id": f"evt_seed_events_{index}",
                    "type": "conversation.ended",
                    "created": created.isoformat(),
                    "data": {"conversation_id": f"conv_seed_{index}"},
                },
                response_body='{"ok":true}',
                created_at=created,
            )
        )
    for index in range(10):
        failed = index in {1, 4, 8}
        created = now - timedelta(hours=index * 11 + 2)
        deliveries.append(
            WebhookDelivery(
                endpoint_id="wh_crm",
                event="contact.created",
                status="failed" if failed else "success",
                status_code=503 if failed else 201,
                attempts=3 if failed else 1,
                latency_ms=round(402 + (index * 47) % 320, 2),
                payload={
                    "id": f"evt_seed_crm_{index}",
                    "type": "contact.created",
                    "created": created.isoformat(),
                    "data": {"contact_id": f"user_seed_{index}"},
                },
                response_body="" if failed else '{"synced":true}',
                error="HTTP 503" if failed else "",
                created_at=created,
            )
        )
    session.add_all(deliveries)
    session.commit()
