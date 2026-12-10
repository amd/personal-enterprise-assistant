// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ChainMember } from "./types";
import { TONE_TEXT } from "./tone";

// Saying out loud what the priority number is made of.
//
// The score comes from `briefing/rank.py:baseline_score` -- a pure function of
// facts the connectors already established, never a model's opinion. That is
// what makes it explainable at all: every term below corresponds to a signal
// computed by string comparison over source data, so naming them is a real
// explanation rather than a plausible-sounding story about one.
//
// Only the signals that actually move the score are listed. `is_recent` and
// `i_participated` are true on almost everything and carry no weight, so
// including them would pad the explanation with noise and make the ones that
// matter harder to see.

export function describeSignals(
  signals: Record<string, unknown>,
  chain: ChainMember | null,
): string[] {
  const reasons: string[] = [];

  if (signals.awaiting_me === true) reasons.push("awaiting your reply");

  // The person, by name, rather than a distance the reader has to decode.
  // Deliberately not derived from `chain_distance`: 1 is manager *or* direct
  // report and 2 is skip-manager *or* peer, so anything phrased off the
  // number alone mislabels half the people it describes. The backend resolves
  // the actual relation from the stored chain; if it found nobody, this says
  // nothing rather than guessing.
  if (chain) reasons.push(chain.phrase);

  if (signals.has_deadline === true) reasons.push("has a deadline");
  if (signals.mentions_me === true && signals.awaiting_me !== true) {
    reasons.push("mentions you");
  }
  if (signals.i_authored === true) reasons.push("you started it");

  return reasons;
}

/** Colour bands for the score. Used in the expanded row, where the number is
 * shown alongside the reasons for it -- the list itself no longer carries a
 * bare score, because out of that context it read as arbitrary. */
export function priorityTone(priority: number): string {
  if (priority >= 80) return TONE_TEXT.error;
  if (priority >= 55) return TONE_TEXT.warn;
  return TONE_TEXT.neutral;
}
