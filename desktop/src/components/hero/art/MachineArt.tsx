// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import laptop from "../../../assets/hero/laptop.webp";
import miniPc from "../../../assets/hero/mini-pc.webp";
import rack from "../../../assets/hero/rack.webp";
import cloud from "../../../assets/hero/cloud.webp";
import type { Tier } from "../tiers";

const artwork = {
  local: { src: laptop, height: 128, arcs: "text-[#935630] dark:text-[#e38c51]" },
  agenthub: { src: miniPc, height: 108, arcs: "text-[#806b2e] dark:text-[#c1a968]" },
  onprem: { src: rack, height: 138, arcs: "text-[#367e80] dark:text-[#70bab7]" },
  cloud: { src: cloud, height: 106, arcs: "text-[#616e7b] dark:text-[#b3bbc4]" },
} satisfies Record<Tier, { src: string; height: number; arcs: string }>;

export function MachineArt({ tier, dimmed = false }: { tier: Tier; dimmed?: boolean }) {
  const { src, height, arcs } = artwork[tier];
  return (
    <div
      aria-hidden="true"
      className={`absolute inset-0 flex items-end justify-center overflow-hidden px-3 pb-[18px] pt-3 ${dimmed ? "grayscale opacity-50" : ""}`}
    >
      <svg
        viewBox="0 0 280 72"
        fill="none"
        stroke="currentColor"
        className={`absolute bottom-0 left-[5%] h-[72px] w-[90%] ${arcs}`}
      >
        <ellipse cx="140" cy="40" rx="89" ry="13" opacity=".28" />
        <ellipse cx="140" cy="40" rx="116" ry="19" opacity=".14" />
        <path d="M13 45 C29 72 247 74 267 45" opacity=".10" />
      </svg>
      <img src={src} alt="" className="relative max-h-full max-w-full object-contain object-bottom" style={{ height }} />
    </div>
  );
}
