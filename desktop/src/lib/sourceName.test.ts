// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from "vitest";
import { connectorFailureMessage, connectorName } from "./sourceName";

const ONENOTE = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/onenote";
const OUTLOOK_MAIL = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/outlook_mail";
const SHARED = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/shared";

describe("account-scoped connector names", () => {
  it("uses the connector suffix instead of the namespace", () => {
    expect(connectorName(ONENOTE)).toBe("OneNote");
  });

  it("uses the canonical Graph status before text inside its body", () => {
    expect(
      connectorFailureMessage(
        ONENOTE,
        "OneNote discovery failed: graph HTTP 503: AADSTS50020 token expired",
      ),
    ).toBe("OneNote is unavailable. We'll try again next sync.");
    expect(
      connectorFailureMessage(ONENOTE, "AuthError: Graph returned 401: upstream body mentioned HTTP 503"),
    ).toBe("OneNote needs reconnecting.");
    expect(
      connectorFailureMessage(ONENOTE, "OneNote discovery failed: Not signed in."),
    ).toBe("OneNote needs reconnecting.");
    expect(
      connectorFailureMessage(ONENOTE, "AuthError: Not signed in."),
    ).toBe("OneNote needs reconnecting.");
    expect(
      connectorFailureMessage(ONENOTE, "unavailable. We'll try again next sync."),
    ).toBe("OneNote is unavailable. We'll try again next sync.");
  });

  it("recognizes the safe-fetch and shared-files Graph envelopes", () => {
    expect(
      connectorFailureMessage(OUTLOOK_MAIL, "UpstreamError: graph HTTP 503: token expired"),
    ).toBe("Outlook Mail is unavailable. We'll try again next sync.");
    expect(
      connectorFailureMessage(SHARED, "sharedWithMe failed: graph HTTP 504: temporary error"),
    ).toBe("Shared files are unavailable. We'll try again next sync.");
  });

  it("does not infer authentication from a canonical non-auth Graph response body", () => {
    expect(
      connectorFailureMessage(ONENOTE, "UpstreamError: graph HTTP 429: token rate limit"),
    ).toBe("OneNote couldn't sync.");
    expect(
      connectorFailureMessage(ONENOTE, "UpstreamError: graph HTTP 500: credential expired"),
    ).toBe("OneNote couldn't sync.");
  });

  it("keeps an unknown account suffix generic", () => {
    const source = "account/microsoft/account-42/2f8c0d33dfb514a0f4b93ce8251afcf9/custom_connector";
    const message = connectorFailureMessage(source, "something failed");
    expect(message).toBe("Connected source couldn't sync.");
    expect(message).not.toContain("account-42");
    expect(message).not.toContain("2f8c0d33dfb514a0f4b93ce8251afcf9");
  });
});
