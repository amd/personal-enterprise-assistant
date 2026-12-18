// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState } from "react";
import type { TaskRow } from "../lib/types";

/**
 * The task explicitly selected for the current chat view. A task card is
 * context the user asked to inspect, not a default briefing restored from a
 * prior session.
 */
export function useCurrentTask(openTasks: TaskRow[]) {
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const currentTaskKey = openTasks.some((task) => task.task_key === selectedKey)
    ? selectedKey
    : null;
  const setCurrentTaskKey = useCallback((key: string | null) => setSelectedKey(key), []);

  return {
    currentTaskKey,
    setCurrentTaskKey,
  };
}
