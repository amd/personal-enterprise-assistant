// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import {
  useAutoConnectPrompt,
  type GatewayHealthLike,
  type HealthLike,
} from "./useAutoConnectPrompt";
import type { AuthState, GatewayHealth } from "../lib/types";

function health(
  state: AuthState | undefined,
  overrides: Partial<HealthLike> = {},
): HealthLike {
  return {
    data: state === undefined ? undefined : { state },
    isLoading: false,
    isError: false,
    ...overrides,
  };
}

function gatewayHealth(
  state: GatewayHealth["state"] | undefined,
  overrides: Partial<GatewayHealthLike> = {},
): GatewayHealthLike {
  return {
    data: state === undefined ? undefined : { state },
    isLoading: false,
    isError: false,
    ...overrides,
  };
}

describe("useAutoConnectPrompt", () => {
  it("opens on an expired session", () => {
    const { result } = renderHook(() => useAutoConnectPrompt(health("expired")));
    expect(result.current.open).toBe(true);
  });

  it("does not open on a healthy session", () => {
    const { result } = renderHook(() => useAutoConnectPrompt(health("ok")));
    expect(result.current.open).toBe(false);
  });

  it("opens for a user who has never connected Microsoft", () => {
    // AC2's "not ok" covers this state too, and AC3 asks for its own
    // auto-open copy -- which only makes sense if it can auto-open.
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health("needs_sign_in")),
    );
    expect(result.current.open).toBe(true);
  });

  it("remembers a dismissal across a remount, so it cannot nag forever", () => {
    // The permanently-`needs_sign_in` user never sees `ok`, so nothing would
    // ever clear an in-memory dismissal for them.
    const first = renderHook(() => useAutoConnectPrompt(health("needs_sign_in")));
    act(() => first.result.current.dismiss());
    expect(first.result.current.open).toBe(false);
    first.unmount();

    const second = renderHook(() =>
      useAutoConnectPrompt(health("needs_sign_in")),
    );
    expect(second.result.current.open).toBe(false);
  });

  it("does not let a needs_sign_in dismissal suppress a later expired", () => {
    // Different situations, and the second is the one this gate exists for.
    const first = renderHook(() => useAutoConnectPrompt(health("needs_sign_in")));
    act(() => first.result.current.dismiss());
    first.unmount();

    const second = renderHook(() => useAutoConnectPrompt(health("expired")));
    expect(second.result.current.open).toBe(true);
  });

  it("clears a persisted dismissal on ok, so a remount is prompted again", () => {
    const first = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("needs_sign_in") } },
    );
    act(() => first.result.current.dismiss());
    first.rerender({ h: health("ok") });
    first.unmount();

    const second = renderHook(() =>
      useAutoConnectPrompt(health("needs_sign_in")),
    );
    expect(second.result.current.open).toBe(true);
  });

  it("does not clear a persisted dismissal on unreachable", () => {
    const first = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("expired") } },
    );
    act(() => first.result.current.dismiss());
    first.rerender({ h: health("unreachable") });
    first.unmount();

    const second = renderHook(() => useAutoConnectPrompt(health("expired")));
    expect(second.result.current.open).toBe(false);
  });

  it("does not open while merely unreachable", () => {
    const { result } = renderHook(() => useAutoConnectPrompt(health("unreachable")));
    expect(result.current.open).toBe(false);
  });

  it("does not open while the query is loading", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health(undefined, { isLoading: true })),
    );
    expect(result.current.open).toBe(false);
  });

  it("does not open while the query is in an error state", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health(undefined, { isError: true })),
    );
    expect(result.current.open).toBe(false);
  });

  it("does not open on the first paint, before any data has arrived", () => {
    const { result } = renderHook(() => useAutoConnectPrompt(health(undefined)));
    expect(result.current.open).toBe(false);
  });

  it("opens on the ok -> expired transition, not just on mounting into expired", () => {
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("ok") } },
    );
    expect(result.current.open).toBe(false);

    rerender({ h: health("expired") });
    expect(result.current.open).toBe(true);
  });

  it("stays closed after being dismissed, across re-renders of the same episode", () => {
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("expired") } },
    );
    expect(result.current.open).toBe(true);

    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);

    rerender({ h: health("expired") });
    expect(result.current.open).toBe(false);
  });

  it("clears a dismissal on ok, and re-arms the gate for the next expired episode", () => {
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("expired") } },
    );
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);

    rerender({ h: health("ok") });
    expect(result.current.open).toBe(false);

    rerender({ h: health("expired") });
    expect(result.current.open).toBe(true);
  });

  it("does NOT clear a dismissal on unreachable", () => {
    // Once the access token lapses while offline, every reading for the rest
    // of a flight or VPN drop comes back `unreachable`; treating that as a
    // good reading would re-arm the gate mid-outage.
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("expired") } },
    );
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);

    rerender({ h: health("unreachable") });
    expect(result.current.open).toBe(false);

    rerender({ h: health("expired") });
    expect(result.current.open).toBe(false);
  });

  it("dismiss() is a pure state change -- it fires no request of any kind", () => {
    // The gate itself never touches the network (no `fetch`, no `authApi`
    // import anywhere in `useAutoConnectPrompt.ts`); this pins that absence
    // directly rather than leaving it to be inferred from the source. The
    // request the rest of issue #29's acceptance criterion is about --
    // `GraphStep`'s one unforced `POST /auth/graph/start` on mount -- is
    // asserted at the component level in `GraphStep.test.tsx`, which is where
    // that call actually lives.
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);

    const { result } = renderHook(() => useAutoConnectPrompt(health("expired")));
    act(() => result.current.dismiss());

    expect(result.current.open).toBe(false);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  // -- The gateway trigger: a second, independent episode -------------------

  it("opens for the gateway when the gateway needs a key, with no Graph trigger at all", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health("ok"), gatewayHealth("needs_key")),
    );
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("gateway");
  });

  it("gateway needs_key outranks an expired Graph session, and opens for the gateway", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health("expired"), gatewayHealth("needs_key")),
    );
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("gateway");
  });

  it("an expired Graph session alone opens for Microsoft", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health("expired"), gatewayHealth("ok")),
    );
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("graph");
  });

  it("unreachable never opens the gateway trigger, same whitelist rule as Graph", () => {
    const { result } = renderHook(() =>
      useAutoConnectPrompt(health("ok"), gatewayHealth("unreachable")),
    );
    expect(result.current.open).toBe(false);
  });

  it("dismissing a gateway needs_key does not suppress a later Graph expired", () => {
    // The precedence test's inverse: once the gateway episode is dismissed,
    // Graph's own trigger must still fire on its own schedule -- a single
    // shared dismissal key would swallow it, which is exactly what keying the
    // two separately (`cos.autoConnectPrompt.dismissedGateway` vs
    // `cos.autoConnectPrompt.dismissed`) exists to prevent.
    const first = renderHook(
      ({ h, g }: { h: HealthLike; g: GatewayHealthLike }) => useAutoConnectPrompt(h, g),
      { initialProps: { h: health("ok"), g: gatewayHealth("needs_key") } },
    );
    expect(first.result.current.open).toBe(true);
    act(() => first.result.current.dismiss());
    expect(first.result.current.open).toBe(false);

    // The gateway's own `needs_key` episode is still dismissed -- it never
    // passed through `ok`, so nothing re-armed it -- and yet Graph's new
    // `expired` still opens the wizard, at Graph's own step 1. A single
    // shared dismissal key would have left this closed.
    first.rerender({ h: health("expired"), g: gatewayHealth("needs_key") });
    expect(first.result.current.open).toBe(true);
    expect(first.result.current.trigger).toBe("graph");
  });

  it("an ok gateway reading re-arms the gateway trigger for its next episode", () => {
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("ok"), g),
      { initialProps: { g: gatewayHealth("needs_key") } },
    );
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);

    rerender({ g: gatewayHealth("ok") });
    expect(result.current.open).toBe(false);

    rerender({ g: gatewayHealth("needs_key") });
    expect(result.current.open).toBe(true);
  });

  it("an ok gateway reading does not re-arm a dismissed Graph episode", () => {
    // The other half of "re-arms only its own trigger": a Graph dismissal
    // must survive the gateway cycling through ok on its own.
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("expired"), g),
      { initialProps: { g: gatewayHealth("needs_key") } },
    );
    // Showing gateway (it outranks); dismiss it first so Graph's own episode
    // is the one left to test.
    act(() => result.current.dismiss());
    rerender({ g: gatewayHealth("ok") }); // gateway episode ends, re-arms itself only
    expect(result.current.open).toBe(true); // Graph's expired is now the one showing
    act(() => result.current.dismiss()); // dismiss Graph's own episode
    expect(result.current.open).toBe(false);

    rerender({ g: gatewayHealth("ok") }); // no change -- gateway was already ok
    expect(result.current.open).toBe(false); // Graph's dismissal must hold
  });

  // -- The open-latch (#167): health opens the wizard, only the user closes it --

  it("stays open for Microsoft after needs_sign_in resolves to ok mid-flow", () => {
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h, gatewayHealth("ok")),
      { initialProps: { h: health("needs_sign_in") } },
    );
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("graph");

    rerender({ h: health("ok") });
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("graph");
  });

  it("stays open for the gateway after the gateway key is saved and reads ok", () => {
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("ok"), g),
      { initialProps: { g: gatewayHealth("needs_key") } },
    );
    expect(result.current.trigger).toBe("gateway");

    rerender({ g: gatewayHealth("ok") });
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("gateway");
  });

  it("closes only through dismiss(), whatever the readings do meanwhile", () => {
    const { result, rerender } = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("needs_sign_in") } },
    );
    for (const h of [
      health("ok"),
      health("unreachable"),
      health(undefined, { isLoading: true }),
      health(undefined, { isError: true }),
      health("ok"),
    ]) {
      rerender({ h });
      expect(result.current.open).toBe(true);
    }
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);
  });

  it("does not change the target when a different trigger appears while open", () => {
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("needs_sign_in"), g),
      { initialProps: { g: gatewayHealth("ok") } },
    );
    expect(result.current.trigger).toBe("graph");

    rerender({ g: gatewayHealth("needs_key") });
    expect(result.current.open).toBe(true);
    expect(result.current.trigger).toBe("graph");
  });

  it("closing after the Graph trigger resolved records no dismissal", () => {
    const first = renderHook(
      ({ h }: { h: HealthLike }) => useAutoConnectPrompt(h),
      { initialProps: { h: health("needs_sign_in") } },
    );
    first.rerender({ h: health("ok") });
    act(() => first.result.current.dismiss());
    expect(first.result.current.open).toBe(false);
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissed")).toBeNull();

    // A later expired session must still prompt, in this mount and the next.
    first.rerender({ h: health("expired") });
    expect(first.result.current.open).toBe(true);
    first.unmount();
    const second = renderHook(() => useAutoConnectPrompt(health("expired")));
    expect(second.result.current.open).toBe(true);
  });

  it("closing after the gateway trigger resolved records no gateway dismissal", () => {
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("ok"), g),
      { initialProps: { g: gatewayHealth("needs_key") } },
    );
    rerender({ g: gatewayHealth("ok") });
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissedGateway")).toBeNull();

    rerender({ g: gatewayHealth("needs_key") });
    expect(result.current.open).toBe(true);
  });

  it("after the gateway resolves, closing does not reopen behind the user for Graph", () => {
    // First run: no key and no Microsoft session. The user pastes the key,
    // walks past the Microsoft step and closes -- the wizard must not come
    // straight back for Microsoft.
    const { result, rerender } = renderHook(
      ({ g }: { g: GatewayHealthLike }) => useAutoConnectPrompt(health("needs_sign_in"), g),
      { initialProps: { g: gatewayHealth("needs_key") } },
    );
    expect(result.current.trigger).toBe("gateway");
    rerender({ g: gatewayHealth("ok") });
    act(() => result.current.dismiss());
    expect(result.current.open).toBe(false);
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissedGateway")).toBeNull();
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissed")).toBe("needs_sign_in");
  });

  it("closing while the trigger is still live persists that state's dismissal", () => {
    const { result } = renderHook(() => useAutoConnectPrompt(health("needs_sign_in")));
    act(() => result.current.dismiss());
    expect(window.localStorage.getItem("cos.autoConnectPrompt.dismissed")).toBe("needs_sign_in");
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});
