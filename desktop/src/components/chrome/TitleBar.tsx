// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { Minus, Square, Copy, X } from "@phosphor-icons/react";
import { isMac } from "../../lib/platform";
import { AlertCenter } from "./AlertCenter";

/**
 * Our own title bar, because the alert button has to sit left of minimise.
 *
 * **This is a real cost, and it is written down rather than approximated.**
 * `decorations: false` hands us the whole frame: the drag region,
 * double-click-to-maximise, and the three buttons. What we get back for it is
 * the one thing Windows will not give us -- a control of our own between the
 * content and the system buttons.
 *
 * What is reproduced:
 *
 * - **Dragging and Aero Snap.** `data-tauri-drag-region` ends in tao's
 *   `drag_window`, which is `ReleaseCapture()` then `WM_NCLBUTTONDOWN` with
 *   `HTCAPTION` -- the same message a native caption sends, so dragging to a
 *   screen edge still snaps. Read, not assumed:
 *   `tao-0.37.1/src/platform_impl/windows/window.rs:503,520-521`. `Win`+arrow
 *   is unaffected either way: it is a shell feature of any resizable window
 *   rather than of the caption.
 * - **Double-click to maximise**, below, by hand. Tauri's drag region does
 *   not do it.
 * - **Resize from every edge.** Not `WS_THICKFRAME` -- tao answers
 *   `WM_NCHITTEST` itself for an undecorated resizable window
 *   (`event_loop.rs:2128-2137`), and with `shadow: true` it only has to
 *   handle the top edge because the DWM frame covers the rest
 *   (`event_loop.rs:2148`). That is why `shadow` is set rather than left
 *   default: it is the window's edge *and* most of its resize behaviour.
 * - **Maximise that respects the taskbar.** An undecorated maximised window
 *   covers it by default; tao adjusts `WM_NCCALCSIZE` for exactly that case
 *   (`event_loop.rs:2081-2083`).
 *
 * What is **not** reproduced, and cannot be from here:
 *
 * - **Snap Layouts** -- the grid flyout Windows 11 shows when you hover the
 *   maximise button. It requires answering `WM_NCHITTEST` with `HTMAXBUTTON`
 *   for the pixels under the cursor, and a DOM element is not part of the
 *   non-client area, so no amount of CSS reaches it. Maximising still works;
 *   the hover flyout does not appear.
 *
 * On macOS the system keeps its own frame and draws its window buttons over
 * the left of this bar (`tauri.macos.conf.json`), so ours are left out and the
 * title starts clear of them.
 *
 * The buttons are deliberately Windows-shaped -- 46x32, square, no radius,
 * red close -- rather than the app's rounded `Button`. A title bar that looks
 * designed is a title bar that looks wrong next to every other window on the
 * desktop.
 */
export function TitleBar({ title }: { title: string }) {
  const [maximized, setMaximized] = useState(false);
  const win = getCurrentWindow();
  const mac = isMac();

  useEffect(() => {
    // The icon has to follow the real state, which changes without us --
    // `Win`+arrow, a double-click, the shell's own snap. `onResized` is the
    // event that covers all of them; polling would lag visibly.
    let cancelled = false;
    const sync = () =>
      void win.isMaximized().then((is) => !cancelled && setMaximized(is));
    sync();
    const unlisten = win.onResized(sync);
    return () => {
      cancelled = true;
      void unlisten.then((off) => off());
    };
  }, [win]);

  return (
    <header
      data-tauri-drag-region
      onDoubleClick={() => void win.toggleMaximize()}
      className="flex items-center h-8 shrink-0 select-none bg-zinc-100 dark:bg-surface-recessed border-b border-zinc-200 dark:border-separator"
    >
      {/* The attribute is matched on the *event target* itself, not walked
          up the tree, so the buttons below need no opt-out -- they are not
          drag regions and a click on one is just a click. The title is, so
          it carries the attribute explicitly.

          The size and ink here are not cosmetic. At `text-xs`/`zinc-500` the
          dark-mode title measured 3.72:1 against this bar's `zinc-900` ground
          -- below the 4.5:1 AA floor for text -- because the AMD neutral ramp
          is darker through its middle than Tailwind's, so a slot that used to
          be a readable grey no longer is. `text-sm`/`zinc-300` restores it to
          6.28:1. Still deliberately plain: the doc comment above argues
          against a *designed* title bar, and one step of size and one of ink
          is not a design. */}
      <span
        data-tauri-drag-region
        className={`flex flex-1 items-center gap-2 min-w-0 pr-3 text-sm font-medium text-zinc-700 dark:text-ink-secondary truncate ${mac ? "pl-20" : "pl-3"}`}
      >
        <img
          src="/brand/priority-icon.svg"
          alt=""
          aria-hidden="true"
          draggable={false}
          className="h-5 w-5 shrink-0 pointer-events-none"
        />
        <span className="truncate pointer-events-none">{title}</span>
      </span>

      <AlertCenter />

      {!mac && <>
        <Control onClick={() => void win.minimize()} label="Minimise">
          <Minus size={13} />
        </Control>
        <Control onClick={() => void win.toggleMaximize()} label={maximized ? "Restore" : "Maximise"}>
          {maximized ? <Copy size={11} /> : <Square size={11} />}
        </Control>
        <Control onClick={() => void win.close()} label="Close" danger>
          <X size={13} />
        </Control>
      </>}
    </header>
  );
}

function Control({
  onClick,
  label,
  danger,
  children,
}: {
  onClick: () => void;
  label: string;
  danger?: boolean;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      aria-label={label}
      title={label}
      className={`h-8 w-11 grid place-items-center text-zinc-500 dark:text-ink-secondary transition-colors ${
        danger
          ? "hover:bg-red-600 hover:text-white"
          : "hover:bg-zinc-200/70 dark:hover:bg-surface-hover"
      }`}
    >
      {children}
    </button>
  );
}
