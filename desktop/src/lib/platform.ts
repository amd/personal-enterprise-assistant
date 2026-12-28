// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What the interface calls things on this desktop. Read at use, so a test can
 * switch platforms by stubbing `navigator.userAgent`. */
export function isMac(): boolean {
  return Boolean(navigator.userAgent?.includes("Macintosh"));
}

export function fileManager(): string {
  return isMac() ? "Finder" : "File Explorer";
}
