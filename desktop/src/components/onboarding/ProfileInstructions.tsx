// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import Markdown from "react-markdown";
import { openUrl } from "@tauri-apps/plugin-opener";
import type { ReactNode } from "react";

function httpsUrl(input: string) {
  try {
    const url = new URL(input);
    if (url.protocol === "https:" && !url.username && !url.password) return url.href;
  } catch {
    // Relative links would navigate the local application itself.
  }
  return "";
}

export function ProfileLink({ href, children }: { href: string; children: ReactNode }) {
  const safe = httpsUrl(href);
  if (!safe) return <>{children}</>;
  return <a href={safe} className="underline" onClick={(event) => {
    event.preventDefault();
    void openUrl(safe);
  }}>{children}</a>;
}

export function ProfileInstructions({ source }: { source: string }) {
  return (
    <div className="space-y-2 text-sm [&_ul]:list-disc [&_ol]:list-decimal [&_li]:ms-5">
      <Markdown skipHtml allowedElements={["p", "ul", "ol", "li", "em", "strong", "a", "br"]}
        unwrapDisallowed urlTransform={httpsUrl}
        components={{ a: ({ href, children }) => <ProfileLink href={href ?? ""}>{children}</ProfileLink> }}>
        {source}
      </Markdown>
    </div>
  );
}
