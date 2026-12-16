"use client";

import * as React from "react";
import {
  Download,
  FileArchive,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  callRecordingDownloadUrl,
  callRecordingExportUrl,
  callRecordingMediaUrl,
  deleteCallRecording,
  getCallRecording,
  recordCallConsent,
  startCallRecording,
} from "@/lib/oneone-api";
import type {
  CallRecordingPolicyInfo,
  CallRecordingState,
  PhoneCall,
  RecordingPolicyStatus,
} from "@/lib/types";

const policyVariant: Record<
  RecordingPolicyStatus,
  "neutral" | "success" | "warning" | "danger" | "info" | "purple"
> = {
  disabled: "neutral",
  blocked: "warning",
  awaiting_disclosure: "info",
  awaiting_consent: "info",
  ready: "success",
  started: "success",
  withdrawn: "danger",
  failed: "danger",
};

const policyLabel: Record<RecordingPolicyStatus, string> = {
  disabled: "Disabled",
  blocked: "Blocked",
  awaiting_disclosure: "Awaiting disclosure",
  awaiting_consent: "Awaiting consent",
  ready: "Ready to capture",
  started: "Capturing",
  withdrawn: "Withdrawn",
  failed: "Failed",
};

function recordingVariant(
  status: string
): "neutral" | "success" | "warning" | "danger" | "info" {
  switch (status) {
    case "available":
      return "success";
    case "processing":
    case "requested":
      return "info";
    case "deletion_pending":
      return "warning";
    case "failed":
      return "danger";
    default:
      return "neutral";
  }
}

function formatBytes(value: number): string {
  if (!value) return "—";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MiB`;
}

function formatDuration(value: number): string {
  const minutes = Math.floor(value / 60);
  const seconds = value % 60;
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}

export function CallRecordingPanel({
  call,
  open,
  onOpenChange,
}: {
  call: PhoneCall;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [state, setState] = React.useState<CallRecordingState | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [busy, setBusy] = React.useState(false);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const next = await getCallRecording(call.id);
      setState(next);
    } catch (cause) {
      toast.error("Could not load the recording", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setLoading(false);
    }
  }, [call.id]);

  React.useEffect(() => {
    if (open) void load();
  }, [open, load]);

  async function runConsent(
    action: "disclosure_played" | "grant" | "deny" | "withdraw"
  ) {
    if (
      action === "withdraw" &&
      !window.confirm(
        "Stop recording and revoke access? Any captured audio will be queued for deletion. The call can continue."
      )
    ) return;

    setBusy(true);
    try {
      const next = await recordCallConsent(call.id, { action });
      setState(next);
      const messages = {
        disclosure_played: "Disclosure recorded",
        grant: "Recording consent granted",
        deny: "Recording consent declined",
        withdraw: "Recording consent withdrawn",
      } as const;
      if (
        action === "withdraw" &&
        next.recording?.deletionStatus === "pending"
      ) {
        toast.success("Recording stop and deletion requested", {
          description: "Access is revoked. Refresh to check deletion progress.",
        });
      } else {
        toast.success(messages[action]);
      }
    } catch (cause) {
      toast.error("Could not record consent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleStart() {
    setBusy(true);
    try {
      await startCallRecording(call.id);
      toast.success("Recording requested");
      await load();
    } catch (cause) {
      toast.error("Could not start recording", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete() {
    setBusy(true);
    try {
      await deleteCallRecording(call.id);
      toast.success("Recording deletion requested");
      await load();
    } catch (cause) {
      toast.error("Could not delete the recording", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  const policy: CallRecordingPolicyInfo | null = state?.policy ?? null;
  const recording = state?.recording ?? null;
  const captureQueued = recording?.status === "requested" && recording.failureReason === "start_pending";
  const recordingExists =
    recording?.status === "requested" ||
    recording?.status === "processing" ||
    recording?.status === "available";
  const canMarkDisclosure =
    policy?.enabled &&
    policy.status === "awaiting_disclosure" &&
    policy.disclosureRequired &&
    !policy.disclosurePlayedAt &&
    Boolean(policy.disclosureText.trim());
  const canRecordConsent =
    policy?.enabled &&
    policy.status === "awaiting_consent" &&
    policy.consentRequired &&
    (!policy.disclosureRequired || Boolean(policy.disclosurePlayedAt));
  const canWithdraw =
    policy?.enabled &&
    policy.status !== "disabled" &&
    policy.status !== "withdrawn" &&
    !policy.consentWithdrawnAt &&
    Boolean(
      policy.consentGrantedAt ||
      policy.captureStartedAt ||
      policy.status === "started" ||
      recordingExists
    );
  const canCapture =
    call.status === "in_progress" &&
    policy?.enabled &&
    (!recording || recording.status === "failed") &&
    (policy.status === "ready" || policy.status === "failed");
  const mayAccessMedia = policy?.status !== "withdrawn";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>Call recording</DialogTitle>
          <DialogDescription>
            {call.direction === "inbound"
              ? `${call.fromNumber} → ${call.phoneNumber}`
              : `${call.phoneNumber} → ${call.toNumber}`}
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          {loading && !state ? (
            <div className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> Loading recording state…
            </div>
          ) : null}

          {policy ? (
            <div className="rounded-lg border border-border bg-surface-subtle p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="size-3.5 text-muted-foreground" />
                  <span className="text-xs font-medium">Recording policy</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Badge variant="outline">{policy.mode}</Badge>
                  <Badge variant={policyVariant[policy.status]} dot>
                    {policyLabel[policy.status]}
                  </Badge>
                </div>
              </div>
              {policy.disclosureText ? (
                <p className="mt-2 text-[11px] leading-relaxed text-muted-foreground">
                  {policy.disclosureText}
                </p>
              ) : null}
              {policy.status === "blocked" && policy.blockedReason ? (
                <p className="mt-1 text-[11px] text-warning">
                  Blocked: {policy.blockedReason.replaceAll("_", " ")}
                </p>
              ) : null}
            </div>
          ) : null}

          {recording ? (
            <div className="rounded-lg border border-border p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium">Captured media</span>
                <Badge variant={recordingVariant(recording.status)} dot>
                  {captureQueued ? "Capture queued" : recording.status.replaceAll("_", " ")}
                </Badge>
              </div>
              <dl className="mt-2 grid grid-cols-2 gap-2 text-[11px] text-muted-foreground">
                <div>
                  <dt className="text-subtle-foreground">Duration</dt>
                  <dd className="font-mono">{formatDuration(recording.durationSec)}</dd>
                </div>
                <div>
                  <dt className="text-subtle-foreground">Size</dt>
                  <dd className="font-mono">{formatBytes(recording.sizeBytes)}</dd>
                </div>
                <div>
                  <dt className="text-subtle-foreground">Channels</dt>
                  <dd className="font-mono">{recording.channels}</dd>
                </div>
                <div>
                  <dt className="text-subtle-foreground">Expires</dt>
                  <dd className="font-mono">
                    {recording.expiresAt
                      ? new Date(recording.expiresAt).toLocaleDateString()
                      : "—"}
                  </dd>
                </div>
              </dl>
              {recording.failureReason && !captureQueued ? (
                <p className="mt-2 text-[11px] text-danger">
                  {recording.failureReason.replaceAll("_", " ")}
                </p>
              ) : null}
              {mayAccessMedia && recording.canPlay ? (
                <audio
                  className="mt-3 w-full"
                  controls
                  preload="none"
                  src={callRecordingMediaUrl(call.id)}
                />
              ) : null}
              <div className="mt-3 flex flex-wrap gap-2">
                {mayAccessMedia && recording.canDownload ? (
                  <Button size="xs" variant="secondary" asChild>
                    <a href={callRecordingDownloadUrl(call.id)} download>
                      <Download className="size-3.5" /> Download
                    </a>
                  </Button>
                ) : null}
                {mayAccessMedia && recording.canExport ? (
                  <Button size="xs" variant="secondary" asChild>
                    <a href={callRecordingExportUrl(call.id)}>
                      <FileArchive className="size-3.5" /> Export
                    </a>
                  </Button>
                ) : null}
                {recording.canDelete ? (
                  <Button
                    size="xs"
                    variant="danger"
                    disabled={busy}
                    onClick={() => void handleDelete()}
                  >
                    <Trash2 className="size-3.5" /> Delete
                  </Button>
                ) : null}
              </div>
            </div>
          ) : state ? (
            <p className="text-xs text-muted-foreground">
              No captured media yet. Recording is stored privately and never exposed as
              a public URL.
            </p>
          ) : null}

          {state?.legacyRecordingUrl ? (
            <p className="text-[11px] text-subtle-foreground">
              A legacy carrier recording URL is attached to this call. It is not part of
              the private recording store.
            </p>
          ) : null}

          {state && state.consentEvents.length > 0 ? (
            <div>
              <span className="text-xs font-medium">Consent evidence</span>
              <ul className="mt-2 space-y-1">
                {state.consentEvents.map((event, index) => (
                  <li
                    key={`${event.eventType}-${event.occurredAt}-${index}`}
                    className="flex items-center justify-between gap-2 rounded-md bg-surface-subtle px-2 py-1.5 text-[11px]"
                  >
                    <span className="font-medium">
                      {event.eventType.replaceAll("_", " ")}
                    </span>
                    <span className="text-subtle-foreground">
                      {event.method.replaceAll("_", " ")} ·{" "}
                      {new Date(event.occurredAt).toLocaleString()}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </DialogBody>
        <DialogFooter>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || loading}
            onClick={() => void load()}
          >
            <RefreshCw className="size-3.5" /> Refresh
          </Button>
          {canMarkDisclosure ? (
            <Button
              size="sm"
              variant="secondary"
              disabled={busy || loading}
              onClick={() => void runConsent("disclosure_played")}
            >
              Mark disclosure played
            </Button>
          ) : null}
          {canRecordConsent ? (
            <>
              <Button
                size="sm"
                variant="secondary"
                disabled={busy || loading}
                onClick={() => void runConsent("grant")}
              >
                Grant consent
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={busy || loading}
                onClick={() => void runConsent("deny")}
              >
                Decline
              </Button>
            </>
          ) : null}
          {canWithdraw ? (
            <Button
              size="sm"
              variant="danger"
              disabled={busy || loading}
              onClick={() => void runConsent("withdraw")}
            >
              {policy.consentGrantedAt ? "Withdraw consent" : "Stop and delete recording"}
            </Button>
          ) : null}
          {canCapture ? (
            <Button size="sm" variant="primary" disabled={busy || loading} onClick={() => void handleStart()}>
              {policy?.status === "failed" ? "Retry capture" : "Start capture"}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
