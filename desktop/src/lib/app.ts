// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * The product name, in one place.
 *
 * Two surfaces show it -- the title bar and Settings' About section -- and
 * they must never disagree about what this app is called. Not read from
 * `tauri.conf.json`'s `productName`, which is the *installer's* name and
 * today carries a ` - PREVIEW` suffix this one deliberately does not.
 */
export const APP_NAME = "Chief of Staff";
