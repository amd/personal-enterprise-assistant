// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import { openUrl } from "@tauri-apps/plugin-opener";
import { invoke } from "@tauri-apps/api/core";
import type { ComponentPropsWithoutRef } from "react";

/**
 * Let a local document link survive to the click handler.
 *
 * react-markdown sanitises every URL through `defaultUrlTransform`, whose
 * allowlist is `/^(https?|ircs?|mailto|xmpp)$/i`. A `file:` href does not
 * match, so it is replaced with the **empty string** -- and an empty href
 * resolves against the page, which in dev is the Vite origin. The symptom is
 * a citation that looks like a link, does nothing when clicked, and copies as
 * `http://localhost:1440/`.
 *
 * That is upstream of everything else here: `follow` below never saw a `file:`
 * URL because there was no longer one to see. Unit-testing the handler in
 * isolation could not catch it, which is why `Markdown.test.tsx` now renders
 * the component.
 *
 * Only `file:` is added, and everything else still goes through the default --
 * `javascript:` stays blocked, which is the protocol that actually matters in
 * markdown written by a model from text it read.
 */
function allowLocalDocuments(url: string): string {
  if (url.toLowerCase().startsWith("file:")) return url;
  return defaultUrlTransform(url);
}

/**
 * Send a clicked link wherever it can actually go.
 *
 * Exported so it can be tested without a webview, and so the failure is
 * *visible*: a refused reveal raises, and swallowing it here would reproduce
 * the silent nothing this function exists to replace. The alert is blunt, but
 * the alternative on a rejected path is a click that does nothing at all,
 * which is indistinguishable from a broken app.
 */
export async function follow(href: string): Promise<void> {
  if (!href.toLowerCase().startsWith("file:")) {
    await openUrl(href);
    return;
  }
  try {
    await invoke("reveal_document", { url: href });
  } catch (error) {
    window.alert(String(error));
  }
}

/**
 * Renders the assistant's reply as markdown rather than as one literal blob
 * of `**` and `[]( )` characters. The model writes markdown whether we parse
 * it or not; the only choice is whether the user sees the formatting or the
 * syntax.
 *
 * react-markdown never executes raw HTML by default -- it parses to a
 * restricted element set and renders through React, not
 * `dangerouslySetInnerHTML`. That matters here specifically: the reply can
 * be steered by attacker-controlled text the agent read (a mail body, a
 * Jira description), so the rendering path for it should carry the same
 * "untrusted content" assumption the read tools do, even though markdown
 * injection and prompt injection are different attacks with different
 * consequences.
 *
 * Links open in the system browser, not the app's own webview -- clicking a
 * cited Outlook or Teams link should not navigate Chief of Staff away from
 * itself.
 *
 * A `file://` citation takes a different route entirely. `openUrl`'s grant
 * (`opener:default`) covers mailto, tel, http and https, so a link to an
 * indexed document was **silently refused** -- the one failure mode worse
 * than an error, because the user sees a link, clicks it, and concludes the
 * app is broken. Widening the grant is not the fix: the href above is written
 * by a model from text it read, so `file:///C:/...exe` reaching the shell's
 * "open" verb would run it. `reveal_document` selects the file in the file
 * manager instead, and only inside a folder the user chose to index.
 */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="prose-chat">
      <ReactMarkdown
        urlTransform={allowLocalDocuments}
        components={{
          p: (props) => <p className="mb-2 last:mb-0 leading-relaxed" {...props} />,
          strong: (props) => <strong className="font-semibold" {...props} />,
          ul: (props) => <ul className="list-disc pl-4 mb-2 last:mb-0 space-y-0.5" {...props} />,
          ol: (props) => <ol className="list-decimal pl-4 mb-2 last:mb-0 space-y-0.5" {...props} />,
          li: (props) => <li {...props} />,
          code: (props) => (
            <code className="font-mono text-[13px] bg-black/10 dark:bg-white/10 rounded px-1" {...props} />
          ),
          // A fenced block is the one element here that cannot be made to
          // wrap, so it is the one that needs somewhere to go. Without this it
          // sets its own width and pushes its container wider -- and a code
          // review now renders inside the 480px side pane, where that surfaces
          // as a horizontal scrollbar across the whole task list rather than
          // on the block that caused it. Nothing was styling `pre` before:
          // `prose-chat` on the wrapper above has no CSS rule behind it
          // anywhere in the project.
          pre: (props) => (
            <pre className="overflow-x-auto max-w-full mb-2 last:mb-0" {...props} />
          ),
          a: ({ href, ...props }: ComponentPropsWithoutRef<"a">) => (
            <a
              href={href}
              onClick={(e) => {
                e.preventDefault();
                if (href) void follow(href);
              }}
              className="text-accent-ink underline underline-offset-2 hover:no-underline cursor-pointer"
              {...props}
            />
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
