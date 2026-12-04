// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useState } from "react";
import { CircleNotch } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import ReactMarkdown from "react-markdown";
import { openUrl } from "@tauri-apps/plugin-opener";
import { api } from "../../lib/api";
import { SectionBrowser } from "../ui/SectionBrowser";

export function useManual() {
  return useQuery({
    queryKey: ["manual"],
    queryFn: api.manual,
    staleTime: Infinity,
    retry: false,
  });
}

/** Resolve only paths within the downloaded repository. */
function resourcePath(section: string, relative: string): string | undefined {
  if (!relative || /^[a-z][a-z0-9+.-]*:|^[\\/]/i.test(relative)) return;
  try {
    const url = new URL(relative, new URL(section, "https://manual.invalid/"));
    if (url.origin === "https://manual.invalid") return decodeURIComponent(url.pathname.slice(1));
  } catch {
    // A malformed link can still show its label.
  }
}

export function ManualView({ manual }: { manual: ReturnType<typeof useManual> }) {
  const [selected, setSelected] = useState("");
  const data = manual.data;
  if (!data) {
    return (
      <div className="h-[600px] max-h-[calc(100vh-12rem)] p-6 text-sm">
        {manual.isFetching ? (
          <p role="status" className="flex items-center gap-2">
            <CircleNotch size={18} className="motion-safe:animate-spin" aria-hidden="true" />
            Loading the user manual…
          </p>
        ) : (
          <p role="alert">The user manual could not be loaded.</p>
        )}
      </div>
    );
  }
  const current = data.sections.find((s) => s.path === selected) ?? data.sections[0];
  if (!current) return <p className="p-6">No manual sections are available.</p>;
  return (
    <SectionBrowser
      label="Manual sections"
      sections={data.sections.map((s) => ({ id: s.path, label: s.title }))}
      current={{ id: current.path, label: current.title }}
      onSelect={setSelected}
    >
      <article className="space-y-3 text-sm leading-relaxed [&_h1]:text-xl [&_h2]:text-lg [&_h3]:text-base [&_h1]:font-semibold [&_h2]:font-semibold [&_h3]:font-semibold [&_ul]:list-disc [&_ol]:list-decimal [&_ul]:pl-6 [&_ol]:pl-6 [&_a]:underline [&_pre]:overflow-x-auto">
        <ReactMarkdown components={{
          img: ({ src, alt }) => {
            const path = typeof src === "string" && resourcePath(current.path, src);
            const image = path && data.images[path];
            if (!image || !/^data:image\/(png|jpe?g|gif|webp);base64,/i.test(image)) return <span>{alt}</span>;
            return <img className="my-3 max-w-full h-auto" src={image} alt={alt ?? ""} />;
          },
          a: ({ href, children }) => {
            const path = href && resourcePath(current.path, href);
            if (path && data.sections.some((s) => s.path === path)) {
              return <a href={href} onClick={(event) => {
                event.preventDefault();
                setSelected(path);
              }}>{children}</a>;
            }
            if (href && /^https?:\/\//i.test(href)) {
              return <a href={href} onClick={(e) => { e.preventDefault(); void openUrl(href); }}>{children}</a>;
            }
            return <span>{children}</span>;
          },
        }}>{current.markdown}</ReactMarkdown>
      </article>
    </SectionBrowser>
  );
}
