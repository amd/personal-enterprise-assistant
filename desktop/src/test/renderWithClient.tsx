// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import type { ReactElement } from "react";
import { render } from "@testing-library/react";
import { QueryClient, QueryClientProvider, type QueryKey } from "@tanstack/react-query";

/** Render a component inside a FRESH `QueryClient`.
 *
 * Two reasons it is a wrapper rather than one shared client. A component that
 * calls `useQuery` throws "No QueryClient set" with no provider at all; and a
 * client shared across tests carries one test's cached rows into the next,
 * which is the same class of leak as the stub's mode and just as quiet.
 *
 * `retry: false` so an error branch resolves in one tick instead of after the
 * app's global backoff, and `gcTime: 0` so nothing outlives the test.
 *
 * `seed` pre-populates the cache, which is the only way to express a component
 * mounting over data that has **already arrived**. Without it every render
 * starts cold, so a component whose first paint differs from its second can
 * only ever be tested in its loading state -- and the warm path is frequently
 * the one that ships: `useAuthStatus` carries a 30s `staleTime`, so a view
 * opened from one that already fetched sees its rows on the first render. Pass
 * nothing and the behaviour is exactly as before.
 */
export function renderWithClient(
  ui: ReactElement,
  seed: Array<[QueryKey, unknown]> = [],
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  for (const [key, value] of seed) client.setQueryData(key, value);
  return {
    ...render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>),
    client,
  };
}
