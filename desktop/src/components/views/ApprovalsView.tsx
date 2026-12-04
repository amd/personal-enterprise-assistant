// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { Bell, CheckCircle, XCircle } from "@phosphor-icons/react";
import {
  useApplyProposal,
  useApproveProposal,
  useProposals,
  useRejectProposal,
} from "../../hooks/useApi";
import { ApprovalCard } from "../ApprovalCard";
import { relativeToNow } from "../../lib/time";
import { EmptyState } from "../ui/EmptyState";
import { SkeletonLines } from "../ui/Skeleton";
import { ErrorBanner } from "../ui/ErrorBanner";
import type { Proposal } from "../../lib/types";

/** `compact` drops the page framing so the same list fits the 480px side pane,
 * which is now the only place it is opened from. */
export function ApprovalsView({ compact = false }: { compact?: boolean } = {}) {
  const pending = useProposals(false);
  const decided = useProposals(true);
  const approve = useApproveProposal();
  const reject = useRejectProposal();
  const apply = useApplyProposal();
  const [actionError, setActionError] = useState<Error | null>(null);

  const recentDecided = (decided.data ?? []).filter((p) => p.status !== "pending").slice(0, 8);

  return (
    <section className={compact ? "p-3" : "p-10 max-w-[640px]"}>
      {!compact && (
        <h1 className="text-xl font-semibold tracking-tight mb-1">Approvals</h1>
      )}
      <p className="text-sm text-zinc-500 dark:text-ink-secondary mb-6">
        Nothing here happens until you say yes.
      </p>

      {pending.isLoading && <SkeletonLines count={4} />}
      {pending.error && <ErrorBanner error={pending.error} />}
      {actionError && (
        <div className="mb-4">
          <ErrorBanner error={actionError} />
        </div>
      )}
      {pending.data && pending.data.length === 0 && (
        <div className="mb-8">
          <EmptyState icon={Bell} title="Nothing waiting for you" />
        </div>
      )}

      <div className="space-y-4 mb-8">
        {pending.data?.map((proposal) => (
          <ApprovalCard
            key={proposal.proposal_id}
            preview={proposal.preview}
            actions={{
              onApprove: async () => {
                setActionError(null);
                try {
                  await approve.mutateAsync({ id: proposal.proposal_id });
                  await apply.mutateAsync(proposal.proposal_id);
                } catch (cause) {
                  setActionError(cause instanceof Error ? cause : new Error("Approval failed."));
                }
              },
              onReject: () => reject.mutate(proposal.proposal_id, { onError: setActionError }),
              pending: approve.isPending || apply.isPending || reject.isPending,
            }}
          />
        ))}
      </div>

      {recentDecided.length > 0 && (
        <>
          <h2 className="text-xs font-medium uppercase tracking-wide text-zinc-500 dark:text-ink-secondary mb-2">
            Recent decisions
          </h2>
          <div className="divide-y divide-zinc-200 dark:divide-separator border-y border-zinc-200 dark:border-separator text-sm">
            {recentDecided.map((proposal) => (
              <RecentDecisionRow key={proposal.proposal_id} proposal={proposal} />
            ))}
          </div>
        </>
      )}
    </section>
  );
}

// What happened, not what was once being asked. `preview.headline` is written
// for a pending card -- "Cancel a meeting and notify everyone invited" is an
// instruction to someone who has not decided yet, so as history it reads as
// six identical rows that say nothing about six different meetings.
const OUTCOMES: Record<string, Record<string, string>> = {
  applied: { cancel: "Cancelled", update: "Rescheduled", create: "Created" },
  approved: { cancel: "Cancelling", update: "Rescheduling", create: "Creating" },
  rejected: { cancel: "Declined a cancel", update: "Declined a change", create: "Declined" },
  failed: { cancel: "Cancel failed", update: "Change failed", create: "Create failed" },
  expired: { cancel: "Expired", update: "Expired", create: "Expired" },
};

function outcomeLabel(proposal: Proposal): string {
  const byAction = OUTCOMES[proposal.status];
  return byAction?.[proposal.action] ?? proposal.status;
}

/** The meeting this was about. Every action's preview carries a Subject line
 * (calendar/preview.py builds it from validated args, never model prose), so
 * the fallback is for a shape we have not seen rather than a common case. */
function subjectOf(proposal: Proposal): string {
  const line = proposal.preview.lines.find(([label]) => label === "Subject");
  return line?.[1] ?? proposal.preview.headline;
}

function RecentDecisionRow({ proposal }: { proposal: Proposal }) {
  const applied = proposal.status === "applied";
  const failed = proposal.status === "failed";
  const Icon = applied ? CheckCircle : XCircle;
  return (
    <div className="flex items-baseline gap-3 py-2.5">
      <Icon
        className={`shrink-0 self-center ${applied ? "text-zinc-900 dark:text-ink-heading" : failed ? "text-rose-500 dark:text-rose-400" : "text-zinc-400 dark:text-ink-secondary"}`}
      />
      <span className={`shrink-0 text-xs font-medium ${failed ? "text-rose-500 dark:text-rose-400" : ""}`}>
        {outcomeLabel(proposal)}
      </span>
      <span className="flex-1 truncate text-zinc-600 dark:text-ink-secondary" title={subjectOf(proposal)}>
        {subjectOf(proposal)}
      </span>
      <span className="text-xs text-zinc-400 dark:text-ink-secondary shrink-0">
        {relativeToNow(proposal.decided_at)}
      </span>
    </div>
  );
}
