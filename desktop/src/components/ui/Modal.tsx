// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { X } from "@phosphor-icons/react";

interface Props {
  title: string;
  detail?: string;
  onClose: () => void;
  closeDisabled?: boolean;
  children: ReactNode;
  width?: number;
  /** Centre vertically; only for fixed-height content, or it jumps as it grows. */
  centered?: boolean;
}

/** The close button is the only dismissal control for this shared dialog. */
export function Modal({
  title, detail, onClose, closeDisabled = false, children, width = 640, centered = false,
}: Props) {
  return createPortal(
    <div
      className={`fixed inset-0 z-40 bg-zinc-900/40 dark:bg-black/60 flex justify-center p-10 ${
        centered ? "items-center" : "items-start"
      }`}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
        style={{ width }}
        className="max-w-full max-h-full flex flex-col rounded-xl border border-zinc-200 dark:border-separator bg-white dark:bg-surface-raised shadow-xl"
      >
        <div className="flex items-start justify-between gap-4 px-6 py-4 border-b border-zinc-200 dark:border-separator shrink-0">
          <div>
            <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
            {detail && (
              <p className="text-sm text-zinc-500 dark:text-ink-secondary mt-0.5">{detail}</p>
            )}
          </div>
          <button
            onClick={onClose}
            disabled={closeDisabled}
            aria-label="Close"
            className="text-zinc-400 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary mt-1 disabled:opacity-50"
          >
            <X size={16} />
          </button>
        </div>
        <div className="overflow-y-auto">{children}</div>
      </div>
    </div>,
    document.body,
  );
}
