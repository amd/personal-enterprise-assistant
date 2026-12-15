// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { connectorFailureMessage, connectorName } from "./sourceName";

const ACCOUNT = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/";
const OUTAGE = "unavailable. We'll try again next sync.";

describe("account-scoped connector names", () => {
  it.each([
    ["onenote", OUTAGE, "OneNote is unavailable. We'll try again next sync."],
    ["outlook_mail", OUTAGE, "Outlook Mail is unavailable. We'll try again next sync."],
    ["shared", OUTAGE, "Shared files are unavailable. We'll try again next sync."],
    ["onenote", "not connected", "OneNote needs reconnecting."],
    ["onenote", "rate limited", "OneNote couldn't sync."],
    ["onenote", "the service had an error", "OneNote couldn't sync."],
    ["custom_connector", "a private error", "Connected source couldn't sync."],
    ["constructor", "a private error", "Connected source couldn't sync."],
  ])("formats %s with %s", (key, error, expected) => {
    expect(connectorFailureMessage(ACCOUNT + key, error)).toBe(expected);
  });

  it("keeps the short Outlook names on the connection screen", () => {
    expect(connectorName("outlook_mail")).toBe("Mail");
    expect(connectorName("outlook_calendar")).toBe("Calendar");
  });
});
