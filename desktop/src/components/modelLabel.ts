// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Put the useful model suffix first while retaining its provider account as a
 * visible disambiguator. The full registry name remains the option value and
 * accessible description, so display compaction never changes a selection.
 */
export function modelLabel(registryName: string): string {
  const separator = registryName.indexOf(".");
  if (separator < 1 || separator === registryName.length - 1) return registryName;
  return `${registryName.slice(separator + 1)} · ${registryName.slice(0, separator)}`;
}
