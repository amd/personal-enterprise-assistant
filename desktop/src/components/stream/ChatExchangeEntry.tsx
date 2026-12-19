// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo } from "react";
import { CheckCircle, Globe, WarningCircle } from "@phosphor-icons/react";
import { ApprovalCard } from "../ApprovalCard";
import { Markdown } from "../ui/Markdown";
import type { ChatMessage } from "../../lib/types";
import type { Exchange } from "../../lib/stream";

/**
 * One question and everything said in reply to it.
 *
 * Moved from `ChatPanel`'s transcript (:258-292) unchanged in what it draws.
 * What changed is the unit: an exchange rather than a loose list of bubbles,
 * which is what makes a chat unit atomic in the merged stream. Nothing can be
 * inserted between a prompt and its replies because the two are one entry.
 *
 * `replies` is a list rather than a single message on purpose: a reply that
 * narrates before a tool call is two assistant bubbles for one question, and a
 * turn that failed is none.
 *
 * The prompt is drawn through the same role-aware bubble as the replies, so a
 * transcript that somehow opens mid-reply still renders that message as an
 * assistant bubble rather than as the user's own words.
 */
export const ChatExchangeEntry = memo(function ChatExchangeEntry({
  exchange,
}: {
  exchange: Exchange;
}) {
  return (
    <div className="space-y-3 text-sm">
      <ChatBubble message={exchange.prompt} />
      {exchange.replies.map((reply) => (
        <ChatBubble key={reply.id} message={reply} />
      ))}
    </div>
  );
});

function ChatBubble({ message }: { message: ChatMessage }) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        {/* Black ink on the gold bubble: white would be 2.30:1. */}
        <div className="bg-accent text-zinc-950 rounded-lg rounded-br-sm px-3 py-2 max-w-[85%]">
          {message.text}
        </div>
      </div>
    );
  }

  const localTools = (message.toolsUsed ?? []).filter((tool) => tool !== "search_public_web" && tool !== "web");

  return (
    <div className="space-y-2">
      {localTools.length > 0 && (
        <div className="flex items-center gap-1.5 text-xs text-zinc-400 dark:text-ink-secondary pl-1">
          <CheckCircle size={13} /> {describeTools(localTools)}
        </div>
      )}
      {message.webSearchStatus === "completed" && (
        <div role="status" className="flex items-center gap-1.5 text-xs text-zinc-400 dark:text-ink-secondary pl-1">
          <Globe size={13} aria-hidden="true" /> Searched the web
        </div>
      )}
      {message.webSearchStatus === "unavailable" && (
        <div role="status" className="flex items-center gap-1.5 text-xs text-warn pl-1">
          <WarningCircle size={13} aria-hidden="true" /> Web search unavailable
        </div>
      )}
      {message.routedCorrectly === false && (
        <div className="flex items-center gap-1.5 text-xs text-warn pl-1">
          <WarningCircle size={13} /> This reply may not have used the assigned
          model.
        </div>
      )}
      <div className="flex justify-start">
        <div className="bg-zinc-200 dark:bg-surface-hover rounded-lg rounded-bl-sm px-3 py-2 max-w-[92%]">
          {/* Markdown is for a *model's* prose and nowhere else -- see
              `SyncEntry`, which deliberately does not import this. */}
          <Markdown text={message.text} />
        </div>
      </div>
      {message.proposals?.map((proposal) => (
        <ApprovalCard
          key={proposal.proposal_id}
          preview={proposal.preview}
          compact
        />
      ))}
    </div>
  );
}

const TOOL_LABELS: Record<string, string> = {
  task: "tasks",
  note: "notes",
  activity: "synced activity",
  calendar: "calendar",
  briefing: "briefing",
  propose_calendar: "calendar proposal",
  // Older conversations retain the original tool names.
  list_tasks: "checked your tasks",
  get_task: "read a task's evidence",
  search_items: "searched your items",
  list_upcoming_events: "checked your calendar",
  get_latest_briefing: "read this morning's briefing",
  list_pending_calendar_proposals: "checked pending approvals",
  propose_create_event: "proposed a new meeting",
  propose_update_event: "proposed a change",
  propose_cancel_event: "proposed a cancellation",
};

function describeTools(tools: string[]): string {
  const seen = Array.from(new Set(tools));
  return seen.map((tool) => TOOL_LABELS[tool] ?? tool).join(", ");
}
