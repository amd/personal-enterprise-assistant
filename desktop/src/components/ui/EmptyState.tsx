// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactNode } from "react";
import type { Icon } from "@phosphor-icons/react";

interface Props {
  icon: Icon;
  title: string;
  detail?: string;
  /** One optional control under the text, e.g. "Start first sync". */
  action?: ReactNode;
}

/** One calm sentence and an icon, no illustration -- per the agreed register. */
export function EmptyState({ icon: IconComponent, title, detail, action }: Props) {
  return (
    <div className="flex flex-col items-center justify-center text-center py-16 px-6 text-zinc-500 dark:text-ink-secondary">
      <IconComponent size={28} weight="light" className="mb-3 opacity-60" />
      <p className="text-sm">{title}</p>
      {detail && <p className="text-xs mt-1 max-w-[36ch]">{detail}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
