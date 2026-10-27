"use client";

import * as React from "react";
import {
  ArrowRight,
  BadgeCheck,
  Bot,
  Check,
  Clock,
  FileText,
  MessageCircle,
  MoreHorizontal,
  Plus,
  Send,
  ShieldCheck,
  Smartphone,
} from "lucide-react";
import { toast } from "sonner";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

type TemplateStatus = "approved" | "pending" | "rejected";

interface MessageTemplate {
  id: string;
  name: string;
  category: "UTILITY" | "MARKETING" | "AUTHENTICATION";
  language: string;
  status: TemplateStatus;
  updatedAt: string;
}

const initialTemplates: MessageTemplate[] = [
  {
    id: "tpl_confirm",
    name: "booking_confirmation",
    category: "UTILITY",
    language: "English (US)",
    status: "approved",
    updatedAt: "Oct 22",
  },
  {
    id: "tpl_reminder",
    name: "appointment_reminder",
    category: "UTILITY",
    language: "English (US)",
    status: "approved",
    updatedAt: "Oct 19",
  },
  {
    id: "tpl_followup",
    name: "stay_followup",
    category: "MARKETING",
    language: "English (UK)",
    status: "pending",
    updatedAt: "Oct 26",
  },
];

const statusStyles: Record<TemplateStatus, "success" | "warning" | "danger"> = {
  approved: "success",
  pending: "warning",
  rejected: "danger",
};

export function WhatsAppView() {
  const [templates, setTemplates] = React.useState(initialTemplates);
  const [connectOpen, setConnectOpen] = React.useState(false);
  const [templateOpen, setTemplateOpen] = React.useState(false);
  const [humanHandoff, setHumanHandoff] = React.useState(true);
  const [readReceipts, setReadReceipts] = React.useState(true);
  const [optedIn, setOptedIn] = React.useState(true);

  const approved = templates.filter((template) => template.status === "approved").length;

  return (
    <PageShell>
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            WhatsApp <Badge variant="success">Sandbox</Badge>
          </span>
        }
        description="Run the support agent inside WhatsApp Business, with templates, opt-in compliance, and human handoff."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast("Meta Business Manager opens in a new tab (mock)")}
            >
              Meta Business Suite
            </Button>
            <Button variant="primary" size="sm" onClick={() => setConnectOpen(true)}>
              Continue setup <ArrowRight className="size-3.5" />
            </Button>
          </>
        }
      />

      <div className="relative mb-5 overflow-hidden rounded-xl border border-[#ccebd7] bg-[linear-gradient(120deg,#f2fbf5,#f8fffa_60%,#eefaf2)] p-5">
        <div className="pointer-events-none absolute -right-10 -top-12 size-48 rounded-full bg-[#d4f3df] blur-2xl opacity-70" />
        <div className="relative flex flex-wrap items-start gap-4">
          <span className="grid size-10 shrink-0 place-items-center rounded-xl bg-[#25d366] text-white shadow-sm">
            <MessageCircle className="size-5" />
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-[13px] font-semibold">Connect your WhatsApp Business account</h2>
              <Badge variant="warning" dot>
                1 of 4 steps complete
              </Badge>
            </div>
            <p className="mt-1 max-w-2xl text-[11px] leading-relaxed text-muted-foreground">
              A sandbox number is ready for testing. Connect Meta Business, verify a production
              number, then assign an agent to start receiving messages.
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-3">
              {[
                { label: "Business account", done: true },
                { label: "Verify number", done: false },
                { label: "Assign agent", done: false },
                { label: "Approve templates", done: false },
              ].map((step, index) => (
                <div key={step.label} className="flex items-center gap-1.5 text-[10px]">
                  <span
                    className={cn(
                      "grid size-4 place-items-center rounded-full text-[8px] font-semibold",
                      step.done
                        ? "bg-[#25d366] text-white"
                        : "border border-border-strong bg-white text-subtle-foreground"
                    )}
                  >
                    {step.done ? <Check className="size-2.5" /> : index + 1}
                  </span>
                  <span className={step.done ? "font-medium" : "text-muted-foreground"}>
                    {step.label}
                  </span>
                  {index < 3 ? <span className="mx-1 h-px w-5 bg-border-strong" /> : null}
                </div>
              ))}
            </div>
          </div>
          <Button variant="secondary" size="sm" onClick={() => setConnectOpen(true)}>
            Resume setup
          </Button>
        </div>
      </div>

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Sandbox number", value: "+1 (555) 015-8899", detail: "Meta test number" },
          { label: "Templates", value: `${approved} / ${templates.length}`, detail: "approved" },
          { label: "Messages · 7d", value: "0", detail: "waiting for production" },
          { label: "Quality rating", value: "—", detail: "available after launch" },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 truncate text-[15px] font-semibold tracking-[-0.02em]">
              {stat.value}
            </div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">{stat.detail}</div>
          </div>
        ))}
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Setup checklist</CardTitle>
                <CardDescription>Everything required before WhatsApp goes live.</CardDescription>
              </div>
              <Badge variant="outline">Sandbox</Badge>
            </CardHeader>
            <CardContent className="space-y-2.5 pt-0">
              {[
                {
                  title: "Connect Meta Business account",
                  detail: "OneOne business app · verified",
                  done: true,
                  action: "Manage",
                },
                {
                  title: "Verify a WhatsApp number",
                  detail: "Use an existing number or request a new one from Meta.",
                  done: false,
                  action: "Verify",
                },
                {
                  title: "Assign an agent",
                  detail: "Support Triage Agent is preselected for the sandbox.",
                  done: false,
                  action: "Assign",
                },
                {
                  title: "Approve message templates",
                  detail: "2 approved · 1 pending review by Meta.",
                  done: false,
                  action: "Review",
                },
              ].map((step) => (
                <div
                  key={step.title}
                  className="flex items-start gap-3 rounded-lg border border-border px-3 py-2.5"
                >
                  <span
                    className={cn(
                      "mt-0.5 grid size-6 shrink-0 place-items-center rounded-full",
                      step.done
                        ? "bg-success-soft text-success"
                        : "border border-border-strong text-subtle-foreground"
                    )}
                  >
                    {step.done ? <Check className="size-3" /> : <Clock className="size-3" />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-[11px] font-medium">{step.title}</div>
                    <div className="text-[10px] text-muted-foreground">{step.detail}</div>
                  </div>
                  <Button
                    variant={step.done ? "ghost" : "secondary"}
                    size="xs"
                    onClick={() =>
                      step.done
                        ? toast("Meta connection settings (mock)")
                        : setConnectOpen(true)
                    }
                  >
                    {step.action}
                  </Button>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Message templates</CardTitle>
                <CardDescription>
                  Pre-approved messages for reminders, confirmations, and follow-ups.
                </CardDescription>
              </div>
              <Button variant="secondary" size="sm" onClick={() => setTemplateOpen(true)}>
                <Plus className="size-3.5" /> New template
              </Button>
            </CardHeader>
            <CardContent className="pt-0">
              <div className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full min-w-[600px] text-left">
                  <thead>
                    <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                      <th className="px-3 py-2.5 font-medium">Template</th>
                      <th className="px-3 py-2.5 font-medium">Category</th>
                      <th className="px-3 py-2.5 font-medium">Language</th>
                      <th className="px-3 py-2.5 font-medium">Status</th>
                      <th className="px-3 py-2.5 font-medium">Updated</th>
                      <th className="w-8 px-3 py-2.5" />
                    </tr>
                  </thead>
                  <tbody>
                    {templates.map((template) => (
                      <tr
                        key={template.id}
                        className="group border-b border-border last:border-0 hover:bg-surface-subtle/50"
                      >
                        <td className="px-3 py-2.5">
                          <div className="flex items-center gap-2">
                            <span className="grid size-6 place-items-center rounded bg-[#e8f8ee] text-[#1a7f45]">
                              <FileText className="size-3" />
                            </span>
                            <span className="font-mono text-[10px] font-medium">
                              {template.name}
                            </span>
                          </div>
                        </td>
                        <td className="px-3 py-2.5">
                          <span className="font-mono text-[9px] text-muted-foreground">
                            {template.category}
                          </span>
                        </td>
                        <td className="px-3 py-2.5 text-[10px] text-muted-foreground">
                          {template.language}
                        </td>
                        <td className="px-3 py-2.5">
                          <Badge variant={statusStyles[template.status]} dot>
                            {template.status}
                          </Badge>
                        </td>
                        <td className="px-3 py-2.5 text-[10px] text-subtle-foreground">
                          {template.updatedAt}
                        </td>
                        <td className="px-3 py-2.5">
                          <button
                            type="button"
                            onClick={() => toast("Template actions (mock)")}
                            className="grid size-6 place-items-center rounded text-muted-foreground opacity-0 transition hover:bg-surface-strong hover:text-foreground group-hover:opacity-100"
                            aria-label="Template actions"
                          >
                            <MoreHorizontal className="size-3.5" />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="mt-2.5 text-[10px] leading-relaxed text-subtle-foreground">
                Templates are submitted to Meta for approval. Marketing templates require opt-in
                before sending.
              </p>
            </CardContent>
          </Card>
        </div>

        <div className="space-y-4">
          <Card className="overflow-hidden">
            <div className="flex items-center gap-2 border-b border-border bg-[#075e54] px-4 py-3 text-white">
              <span className="grid size-8 place-items-center rounded-full bg-white/15">
                <Bot className="size-4" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-[11px] font-semibold">OneOne Concierge</div>
                <div className="flex items-center gap-1 text-[9px] text-white/70">
                  <span className="size-1.5 rounded-full bg-[#4ade80]" /> online · sandbox
                </div>
              </div>
              <BadgeCheck className="size-4 text-white/70" />
            </div>
            <div className="space-y-2.5 bg-[#efeae2] px-3 py-4">
              <div className="mx-auto w-fit rounded-md bg-[#ffeecd] px-2 py-1 text-center text-[8px] text-[#7a6a4a]">
                Today
              </div>
              <ChatBubble side="in">
                Hi! Do you have a room available this Friday for two nights?
              </ChatBubble>
              <ChatBubble side="out">
                Hi Maya! Yes — I have a deluxe king at $189/night. Would you like me to hold it
                while you decide?
              </ChatBubble>
              <ChatBubble side="in">Yes please. Can I check in early?</ChatBubble>
              <ChatBubble side="out">
                Held for 15 minutes. Early check-in is available from 1 PM for $25. I can add it
                to the booking.
              </ChatBubble>
              <div className="flex justify-end">
                <span className="rounded-md bg-[#dcf8c6] px-2 py-1 text-[8px] text-[#5b7a4a] shadow-sm">
                  Agent is typing...
                </span>
              </div>
            </div>
            <div className="border-t border-border px-3 py-2.5">
              <div className="flex items-center gap-2 rounded-full border border-border bg-surface-subtle px-3 py-1.5 text-[10px] text-subtle-foreground">
                <MessageCircle className="size-3" /> Preview only · production unlocks after setup
              </div>
            </div>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Messaging policy</CardTitle>
                <CardDescription>Applied to every WhatsApp conversation.</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <PolicyRow
                icon={ShieldCheck}
                title="Human handoff"
                detail="Escalate after 2 failed intents"
                checked={humanHandoff}
                onChange={setHumanHandoff}
              />
              <PolicyRow
                icon={Check}
                title="Read receipts"
                detail="Mark inbound messages as read"
                checked={readReceipts}
                onChange={setReadReceipts}
              />
              <PolicyRow
                icon={Smartphone}
                title="Opt-in enforcement"
                detail="Block marketing without consent"
                checked={optedIn}
                onChange={setOptedIn}
              />
              <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle p-2.5 text-[10px] leading-relaxed text-muted-foreground">
                <Clock className="mt-0.5 size-3 shrink-0" />
                The 24-hour customer service window is tracked per contact. Outside it, only
                approved templates can be sent.
              </div>
            </CardContent>
          </Card>
        </div>
      </div>

      <ConnectWhatsAppDialog open={connectOpen} onOpenChange={setConnectOpen} />
      <TemplateDialog
        open={templateOpen}
        onOpenChange={setTemplateOpen}
        onCreate={(template) => {
          setTemplates((current) => [template, ...current]);
          setTemplateOpen(false);
          toast.success("Template submitted to Meta", {
            description: "Approval usually takes a few minutes in the sandbox.",
          });
        }}
      />
    </PageShell>
  );
}

function ChatBubble({
  side,
  children,
}: {
  side: "in" | "out";
  children: React.ReactNode;
}) {
  return (
    <div className={cn("flex", side === "out" ? "justify-end" : "justify-start")}>
      <div
        className={cn(
          "max-w-[85%] rounded-lg px-2.5 py-1.5 text-[10px] leading-relaxed shadow-sm",
          side === "out" ? "bg-[#dcf8c6] text-[#1f2b1a]" : "bg-white text-[#2a2a28]"
        )}
      >
        {children}
        <div className="mt-0.5 text-right text-[7px] text-black/35">10:24 AM</div>
      </div>
    </div>
  );
}

function PolicyRow({
  icon: Icon,
  title,
  detail,
  checked,
  onChange,
}: {
  icon: typeof ShieldCheck;
  title: string;
  detail: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div className="flex items-start gap-2.5">
      <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-md bg-surface-strong text-muted-foreground">
        <Icon className="size-3" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[11px] font-medium">{title}</div>
        <div className="text-[10px] text-muted-foreground">{detail}</div>
      </div>
      <Switch checked={checked} onCheckedChange={onChange} />
    </div>
  );
}

function ConnectWhatsAppDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [step, setStep] = React.useState(0);
  const steps = [
    {
      title: "Connect Meta Business",
      body: "Authorize OneOne in Meta Business Manager. We request only whatsapp_business_messaging and business_management.",
    },
    {
      title: "Verify your number",
      body: "Add a production number or keep using the sandbox number for testing. Verification takes about 2 minutes.",
    },
    {
      title: "Assign an agent",
      body: "Choose the agent that answers WhatsApp messages. It keeps the same knowledge and tools as other channels.",
    },
  ];
  const current = steps[step];

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) setStep(0);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{current.title}</DialogTitle>
          <DialogDescription>Step {step + 1} of {steps.length} · WhatsApp setup</DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <div className="flex gap-1">
            {steps.map((_, index) => (
              <span
                key={index}
                className={cn(
                  "h-1 flex-1 rounded-full",
                  index <= step ? "bg-[#25d366]" : "bg-surface-strong"
                )}
              />
            ))}
          </div>
          <p className="text-[11px] leading-relaxed text-muted-foreground">{current.body}</p>
          {step === 0 ? (
            <div className="flex items-center gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px]">
              <BadgeCheck className="size-3.5 text-[#25d366]" /> OneOne Labs · Meta Business
              partner app
            </div>
          ) : null}
          {step === 1 ? (
            <Field label="WhatsApp Business number">
              <Input defaultValue="+1 (555) 015-8899" />
            </Field>
          ) : null}
          {step === 2 ? (
            <Field label="Agent">
              <Select defaultValue="support-triage-agent">
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="support-triage-agent">Support Triage Agent</SelectItem>
                  <SelectItem value="hotel-reservation-agent">Hotel Reservation Agent</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => (step === 0 ? onOpenChange(false) : setStep(step - 1))}
          >
            {step === 0 ? "Cancel" : "Back"}
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              if (step < steps.length - 1) {
                setStep(step + 1);
                return;
              }
              onOpenChange(false);
              setStep(0);
              toast.success("WhatsApp sandbox linked", {
                description: "Assign a production number whenever you're ready.",
              });
            }}
          >
            {step === steps.length - 1 ? "Finish setup" : "Continue"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TemplateDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (template: MessageTemplate) => void;
}) {
  const [name, setName] = React.useState("");
  const [category, setCategory] = React.useState<MessageTemplate["category"]>("UTILITY");
  const [body, setBody] = React.useState("");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New message template</DialogTitle>
          <DialogDescription>
            Templates need Meta approval before they can be used outside the 24-hour window.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Template name">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="late_checkout_offer"
            />
          </Field>
          <Field label="Category">
            <Select
              value={category}
              onValueChange={(value) => setCategory(value as MessageTemplate["category"])}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="UTILITY">Utility</SelectItem>
                <SelectItem value="MARKETING">Marketing</SelectItem>
                <SelectItem value="AUTHENTICATION">Authentication</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Body">
            <Textarea
              value={body}
              onChange={(event) => setBody(event.target.value)}
              placeholder="Hi {{1}}, your reservation is confirmed for {{2}}. Reply STOP to opt out."
              className="min-h-24"
            />
          </Field>
          <div className="flex items-center gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] text-muted-foreground">
            <Send className="size-3.5 shrink-0" /> Variables use the {"{{1}}"} syntax. You can
            preview the rendered message after submitting.
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!name.trim() || !body.trim()}
            onClick={() => {
              onCreate({
                id: `tpl_${Date.now()}`,
                name: name.trim(),
                category,
                language: "English (US)",
                status: "pending",
                updatedAt: "Just now",
              });
              setName("");
              setBody("");
            }}
          >
            Submit for approval
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
