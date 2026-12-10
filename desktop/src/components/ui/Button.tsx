// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "outline" | "ghost";

// `text-zinc-950` (#000000), not `text-white`, on the gold fill: white on
// #C1A968 is 2.30:1 and fails WCAG AA, black is 9.14:1 and passes AAA. The
// gold fill is the same in both themes, so the ink is black in both.
const VARIANTS: Record<Variant, string> = {
  primary: "bg-accent text-zinc-950 hover:bg-accent/90",
  outline:
    "border border-zinc-300 dark:border-control hover:bg-zinc-100 dark:hover:bg-surface-hover",
  ghost: "text-zinc-500 dark:text-ink-secondary hover:text-zinc-700 dark:hover:text-ink-primary",
};

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  children: ReactNode;
}

/** One radius, one active-press affordance, everywhere a click matters. */
export function Button({ variant = "outline", className = "", children, ...rest }: Props) {
  return (
    <button
      className={`active:scale-[0.98] transition-transform px-4 py-1.5 rounded-md text-sm font-medium disabled:opacity-50 disabled:pointer-events-none ${VARIANTS[variant]} ${className}`}
      {...rest}
    >
      {children}
    </button>
  );
}
