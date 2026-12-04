// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from "react";

type Theme = "dark" | "light";
const STORAGE_KEY = "cos.theme";

function systemPreference(): Theme {
  return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

function apply(theme: Theme): void {
  document.documentElement.classList.toggle("dark", theme === "dark");
}

/**
 * Dark-first with a manual override. `null` in storage means "follow the
 * system", which is why an explicit toggle writes a value and nothing here
 * ever writes `null` back -- once a user picks a side, the app stops
 * guessing for them.
 */
export function useTheme(): { theme: Theme; toggle: () => void } {
  const [theme, setTheme] = useState<Theme>(() => {
    const stored = localStorage.getItem(STORAGE_KEY);
    return stored === "light" || stored === "dark" ? stored : systemPreference();
  });

  useEffect(() => apply(theme), [theme]);

  useEffect(() => {
    if (localStorage.getItem(STORAGE_KEY)) return; // user already overrode
    const media = window.matchMedia("(prefers-color-scheme: light)");
    const onChange = () => setTheme(systemPreference());
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  // There are two windows, and `storage` is how the other one hears about a
  // toggle. The dictation overlay is a separate document on the same origin,
  // so without this it keeps whichever theme it was loaded with -- a white
  // bar appearing over a dark app until the next restart. The event does not
  // fire in the document that wrote the value, so the window doing the
  // toggling is unaffected.
  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== STORAGE_KEY) return;
      if (event.newValue === "light" || event.newValue === "dark") {
        setTheme(event.newValue);
      }
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const toggle = useCallback(() => {
    setTheme((current) => {
      const next = current === "dark" ? "light" : "dark";
      localStorage.setItem(STORAGE_KEY, next);
      return next;
    });
  }, []);

  return { theme, toggle };
}
