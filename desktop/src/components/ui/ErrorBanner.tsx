// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { WarningCircle } from "@phosphor-icons/react";
import { APP_NAME } from "../../lib/app";
import { BackendUnreachableError } from "../../lib/api";

/**
 * The honest analog of the backend's own degraded-briefing story: a failed
 * source gets a banner in the narrative, not a blank screen. This is that
 * same idea at the transport layer -- `cos serve` not running is a plain,
 * calm state to show, not an unhandled promise rejection.
 */
export function ErrorBanner({ error }: { error: unknown }) {
  const message =
    error instanceof BackendUnreachableError
      ? `Could not reach the ${APP_NAME} service. Start it with \`cos serve\`.`
      : error instanceof Error
        ? error.message
        : "Something went wrong.";

  return (
    <div className="flex items-start gap-2 rounded-md bg-rose-500/10 text-rose-700 dark:text-rose-400 text-sm px-3 py-2.5">
      <WarningCircle size={16} className="mt-0.5 shrink-0" />
      <span>{message}</span>
    </div>
  );
}
