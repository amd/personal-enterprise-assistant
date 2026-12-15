// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { SyncListener } from "./components/SyncListener";
import { VoiceHotkeyBinder } from "./components/VoiceHotkeyBinder";
import { ModelActivityListener } from "./components/ModelActivityListener";
import { RoutingProfileMigration } from "./components/RoutingProfileMigration";
import { Toasts } from "./components/chrome/Toasts";
import { AlertProvider } from "./hooks/useAlerts";
import { UpdateNotice, UpdateProvider } from "./components/updates/Updates";
import "./styles/global.css";
import { diagnostic } from "./lib/diagnostics";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 30_000,
    },
  },
});

ReactDOM.createRoot(document.getElementById("root") as HTMLElement, {
  onCaughtError: (error, info) => {
    diagnostic("react_caught", error);
    console.error(error, info.componentStack);
  },
  onUncaughtError: (error, info) => {
    diagnostic("react_uncaught", error);
    console.error(error, info.componentStack);
  },
  onRecoverableError: (error) => {
    diagnostic("react_recoverable", error);
    console.error(error);
  },
}).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <AlertProvider>
        <SyncListener>
          <RoutingProfileMigration />
          <VoiceHotkeyBinder />
          <ModelActivityListener />
          <UpdateProvider>
            <App />
            <UpdateNotice />
          </UpdateProvider>
          <Toasts />
        </SyncListener>
      </AlertProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
