// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { CalendarCheck } from "@phosphor-icons/react";
import { useProposal, useProposalDecision } from "../hooks/useApi";
import { ErrorBanner } from "./ui/ErrorBanner";
import type { ChatProposal, Proposal, ProposalPreview } from "../lib/types";

interface Props {
  preview: ProposalPreview;
  actions?: {
    onApprove: () => void;
    onReject: () => void;
    pending?: boolean;
  };
  compact?: boolean;
}

/**
 * The one card. Rendered identically whether it appears in the Approvals
 * view or inline in a Chat reply, because it is the same object either way:
 * a proposal the gate built from validated arguments, never model prose.
 */
export function ApprovalCard({ preview, actions, compact = false }: Props) {
  return (
    <div
      className={`rounded-lg border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised ${compact ? "p-3" : "p-5"}`}
    >
      <div className="flex items-center gap-2 mb-3">
        <CalendarCheck size={compact ? 14 : 18} className="text-accent-ink shrink-0" />
        <h3 className={compact ? "text-xs font-medium" : "font-medium"}>{preview.headline}</h3>
      </div>

      <dl className={`space-y-2 ${compact ? "text-xs" : "text-sm"} mb-3`}>
        {preview.lines.map(([label, value]) => (
          <div key={label} className="flex gap-3">
            <dt className="w-20 shrink-0 text-zinc-500 dark:text-ink-secondary">{label}</dt>
            <dd className={label.endsWith("->") || label.includes("Starts") || label.includes("Ends") ? "font-mono text-[13px]" : ""}>
              {value}
            </dd>
          </div>
        ))}
      </dl>

      <div className="text-xs text-zinc-500 dark:text-ink-secondary border-t border-zinc-100 dark:border-separator pt-2.5 mb-1">
        Notifies {preview.notifies.length}
        {preview.notifies.length > 0 ? `: ${preview.notifies.join(", ")}` : " (nobody)"}
      </div>

      {preview.warnings.map((warning) => (
        <p key={warning} className="text-xs text-warn mt-1">
          ! {warning}
        </p>
      ))}

      {actions && (
        <div className="flex items-center gap-2 mt-4">
          <button
            onClick={actions.onApprove}
            disabled={actions.pending}
            className="active:scale-[0.98] transition-transform px-4 py-1.5 rounded-md bg-accent text-zinc-950 text-sm font-medium hover:bg-accent/90 disabled:opacity-50"
          >
            Approve
          </button>
          <button
            onClick={actions.onReject}
            disabled={actions.pending}
            className="active:scale-[0.98] transition-transform px-4 py-1.5 rounded-md border border-zinc-300 dark:border-control text-sm hover:bg-zinc-100 dark:hover:bg-surface-hover disabled:opacity-50"
          >
            Reject
          </button>
        </div>
      )}
    </div>
  );
}

const statusText: Record<Proposal["status"], string> = {
  pending: "Waiting for approval",
  approved: "Approved, awaiting calendar update",
  edited: "Edited",
  applied: "Applied to calendar",
  rejected: "Rejected",
  expired: "Expired",
  failed: "Calendar update failed",
};

export function ChatApprovalCard({ proposal }: { proposal: ChatProposal }) {
  const current = useProposal(proposal.proposal_id);
  const decision = useProposalDecision();
  const error = decision.error ?? current.error;
  const live = current.data;
  return (
    <div className="space-y-2">
      <ApprovalCard
        preview={live?.preview ?? proposal.preview}
        compact
        actions={live?.status === "pending" && !current.error
          ? decision.actions(live.proposal_id)
          : undefined}
      />
      {live && live.status !== "pending" && (
        <p role="status" className="text-xs text-zinc-600 dark:text-ink-secondary">
          {statusText[live.status]}
        </p>
      )}
      {error && <ErrorBanner error={error} />}
    </div>
  );
}

export function proposalStatusTone(status: Proposal["status"]): "ok" | "warn" | "error" | "neutral" {
  switch (status) {
    case "applied":
      return "ok";
    case "pending":
      return "warn";
    case "failed":
      return "error";
    default:
      return "neutral";
  }
}
