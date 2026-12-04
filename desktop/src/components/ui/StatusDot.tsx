// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { TONE_FILL, type Tone } from "../../lib/tone";

// Colour here is always real semantic state -- sync health, proposal status,
// a calendar conflict -- never decoration. That is the one exception the
// design skill carves out for a colored dot, and the only reason this
// component exists.
//
// The four literals that used to live here now come from `lib/tone`, which is
// the single place the AMD brand ruling on error/warn/ok colours will land.

export function StatusDot({ tone }: { tone: Tone }) {
  return <span className={`inline-block w-1.5 h-1.5 rounded-full ${TONE_FILL[tone]}`} />;
}
