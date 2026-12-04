// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo } from "react";
import { ApprovalCard } from "../ApprovalCard";
import type { ChatProposal } from "../../lib/types";

/**
 * Approvals left over from an earlier turn of a reopened chat.
 *
 * Moved from `ChatPanel.tsx:187-199`, and still terminal for the same reason:
 * a proposal records the thread it came from but not the message, so pinning
 * one to a bubble would be an invented attribution -- on the calendar-approval
 * path, which is a security boundary rather than a presentation detail.
 * `lib/stream.ts` sorts this kind last so that stays true once sync runs are
 * interleaved with the conversation.
 */
export const PendingProposals = memo(function PendingProposals({
  proposals,
}: {
  proposals: ChatProposal[];
}) {
  return (
    <div className="space-y-2">
      <p className="text-xs text-zinc-400 dark:text-ink-secondary pl-1">
        Still awaiting you
      </p>
      {proposals.map((proposal) => (
        <ApprovalCard
          key={proposal.proposal_id}
          preview={proposal.preview}
          compact
        />
      ))}
    </div>
  );
});
