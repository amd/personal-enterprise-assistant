// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from "react";
import { useDemoMode } from "./useDemoMode";

/** Note the sense: `"1"` is COLLAPSED, and an absent key now means EXPANDED.
 *
 * `.v2`, not a bare rename, and that suffix is the whole point of this
 * change rather than decoration on it. This hook writes the resolved value
 * on first mount (see below), which is exactly what makes a bare default
 * flip unreachable: every install since #115 shipped already has `"1"`
 * sitting in `cos.chatsPane.collapsed` from that first mount, so "absent key"
 * stopped being a real state for anyone who had ever launched the app. Flip
 * the default under the same key and every existing user reads back their
 * own `"1"` forever -- the new default would only ever apply to an install
 * that has literally never started. Moving to a new key is what makes
 * "absent" genuinely mean "never chose" again, for long enough to apply the
 * new default once.
 *
 * `cos.chatsPane.collapsed` is deliberately left orphaned rather than
 * migrated or cleared -- same reasoning this file already gives for
 * `cos.agentActivity.collapsed`: deleting a user's stored preference is a
 * step a revert could not undo, and reading the old key forward would just
 * reintroduce the trap this migration exists to escape.
 *
 * The sense itself is unchanged from before: `"1"` is COLLAPSED. Only what an
 * *absent* key means flipped, from collapsed to expanded -- which is still
 * the opposite of what the obvious reading of the name suggests, so the note
 * survives the key's own rename.
 */
export const CHATS_PANE_COLLAPSED_KEY = "cos.chatsPane.collapsed.v2";

/**
 * Whether the left chat-history pane is showing as a 56px icon rail.
 *
 * Owned by `App.tsx` because the grid template and the pane itself both need
 * the answer. It is a hook rather than a plain `useState` purely so the
 * persistence branches can be tested without standing up an `App.test.tsx`;
 * it saves no lines in `App.tsx` and is not meant to.
 *
 * `localStorage` access is wrapped in try/catch for the same reason
 * `useCurrentTask.ts:33-35` wraps its own: a Tauri webview can run with
 * storage disabled, and this must degrade to in-memory state rather than crash
 * the app. The failure direction is chosen, not incidental -- an unreadable
 * store yields the *shipped* default, expanded, same as a fresh install that
 * has never written a preference. Falling back to collapsed instead would
 * make a storage failure indistinguishable from a deliberate choice to
 * collapse, which is a worse state to land a user in silently than the one
 * everybody else sees by default.
 *
 * A failed **write** is accepted divergence for this process only. The app
 * declares a second window (`overlay`) on the same origin, so both webviews
 * share one storage bucket and a remount can silently revert a choice that
 * never landed. Making that correct would mean a round trip through the
 * backend for a piece of view state, which is not worth it.
 *
 * The resolved value is written on **first mount**, not only on toggle. Without
 * that, storage cannot tell "never chose" from "chose expanded" -- both are an
 * absent key -- and flipping the shipped default again later would silently
 * move every user who had deliberately expanded it. (It is exactly this
 * property that forced the key rename above: the previous default flip had
 * nothing to key off of, because the old key's first-mount write had already
 * turned "absent" into "collapsed, chosen or not" for every existing user.)
 */
/**
 * **Demo mode forces this pane collapsed, and does not record that choice.**
 * The demo layout shows its own task list in the right pane and wants the
 * room for the chat. `enabled` overrides the *returned* value rather than
 * writing `"1"`, so turning demo off restores whatever the user had.
 * `toggle` stays live and still moves the stored preference.
 */
export function useChatsPaneCollapsed(): { collapsed: boolean; toggle: () => void } {
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(CHATS_PANE_COLLAPSED_KEY) === "1";
    } catch {
      return false;
    }
  });

  // The write is keyed on the rendered value rather than performed inside
  // `toggle`, which is what makes "storage agrees with the screen" structural
  // instead of a property of each call site. A `toggle` that wrote from its
  // own closure could observe a stale `collapsed` -- two toggles in one render
  // cycle would flip the state twice and write the same value twice, leaving
  // storage asserting the opposite of what is on screen.
  //
  // It also covers the first mount, which is what makes an absent key mean
  // "fresh install" permanently. React StrictMode (`main.tsx:22`) double-
  // invokes effects in dev; writing the same value twice is a no-op, which is
  // exactly why this is safe here and would not have been inside a functional
  // updater.
  useEffect(() => {
    try {
      window.localStorage.setItem(CHATS_PANE_COLLAPSED_KEY, collapsed ? "1" : "0");
    } catch {
      // Storage disabled -- in-memory state still changed, and the pane still
      // moves. See the divergence note above.
    }
  }, [collapsed]);

  // Empty dependency list: `toggle` reads nothing from its closure, so its
  // identity is stable and `ChatsPane` does not re-render for a new function.
  const toggle = useCallback(() => setCollapsed((current) => !current), []);

  const demo = useDemoMode();

  return { collapsed: demo.enabled || collapsed, toggle };
}
