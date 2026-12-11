// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useId, type ReactNode } from "react";

interface Section {
  id: string;
  label: string;
}

export function SectionBrowser({ label, sections, current, onSelect, navigationDisabled = false, children }: {
  label: string;
  sections: Section[];
  current: Section;
  onSelect: (id: string) => void;
  navigationDisabled?: boolean;
  children: ReactNode;
}) {
  const detailId = useId();
  return (
    <div className="flex h-[600px] max-h-[calc(100vh-12rem)]">
      <nav
        aria-label={label}
        className="w-48 shrink-0 border-r border-zinc-200 dark:border-separator p-3 space-y-0.5 overflow-y-auto"
      >
        {sections.map((s) => {
          const active = s.id === current.id;
          return (
            <button
              key={s.id}
              type="button"
              onClick={() => onSelect(s.id)}
              disabled={navigationDisabled}
              aria-current={active ? "page" : undefined}
              aria-controls={detailId}
              className={`block w-full text-left px-2.5 py-1.5 rounded-md text-sm transition-colors disabled:opacity-50 ${
                active
                  ? "bg-zinc-200 dark:bg-surface-hover dark:ring-1 dark:ring-inset dark:ring-control font-medium"
                  : "text-zinc-600 dark:text-ink-secondary hover:bg-zinc-200/60 dark:hover:bg-surface-hover"
              }`}
            >
              {s.label}
            </button>
          );
        })}
      </nav>
      <section
        key={current.id}
        id={detailId}
        aria-label={current.label}
        className="flex-1 min-w-0 overflow-y-auto px-6 py-6"
      >
        {children}
      </section>
    </div>
  );
}
