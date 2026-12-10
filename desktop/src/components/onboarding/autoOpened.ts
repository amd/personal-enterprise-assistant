// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createContext, useContext } from "react";

/**
 * Whether the wizard currently on screen opened itself.
 *
 * A context rather than a prop, and that is the unusual choice here, so it is
 * worth saying why. The Microsoft screen is constructed inside the
 * module-level `STEPS` array in `ConnectWizard.tsx` and invoked through
 * `Step.body`, so a prop would mean widening that signature -- and `STEPS` is
 * the surface issue #38 is actively rewriting. A provider wrapped around
 * `<ConnectWizard>` from `App` reaches the same component through a file
 * neither issue needs to touch.
 *
 * **Defaults to `false`, and the default is the safe one.** Absent a
 * provider -- a test rendering the step directly, or any future caller --
 * the screen behaves as though a human clicked their way to it, which is the
 * behaviour that was already there.
 *
 * What reads it: `docs/connect_wizard_spec.md`'s Microsoft section requires
 * that a screen reached by an automatic open must not mint a device code on
 * mount, because no click is in the chain. That rule is the authority; this is
 * only the wire it travels on -- and since issue #38 landed, the wizard passes
 * `force` on *every* mount, so this context is the only thing standing between
 * an automatic open and a device code nobody asked for.
 */
export const AutoOpenedContext = createContext(false);

export function useOpenedAutomatically(): boolean {
  return useContext(AutoOpenedContext);
}
