# Desktop shell

Tauri 2 + React + TypeScript. This is the product surface; the Python service in
`../src` does the work.

## Running it

Two processes, and the service has to be first:

```bash
cos serve            # in the repo root: API on 127.0.0.1:8765, SSE, 7am schedule

npm install
npm run tauri dev
```

Needs Node 20+ and a [Rust toolchain](https://rustup.rs) — Tauri compiles a native
shell, so `cargo` must be on PATH. See [Developer setup](../docs/developer/development.md)
for the service setup that has to happen before any of this shows data.

```bash
npx tsc --noEmit     # the type bar; expected clean
npx vite build       # bundles to dist/
```

## How it talks to the service

**The API token is never in the front end.** `src-tauri` spawns
`cos internal api-token` at startup and reads its stdout — the same pattern
`git credential fill` uses. The token lives in the Rust side's memory and is handed
to the webview through an `invoke` call, so it is never in a config file, a URL, or
anything the browser persists.

Every request carries it as a bearer header (`src/lib/api.ts`). The service checks
the token *and* the `Host` header: binding to loopback does not stop DNS rebinding,
and a cookie would not stop CSRF, which is why it is neither.

`tauri dev` serves the app from the Vite dev server rather than `tauri://localhost`,
so requests are cross-origin and need a CORS preflight answered. That is the one
reason `api/app.py` has `CORSMiddleware` at all, and its origin list is deliberately
no wider than the `Host` check already allows.

## Layout

```
src/
  App.tsx              the three-pane shell; Tasks is the landing view
  components/
    views/             Tasks, Approvals, Settings
    ModelPanel.tsx     which model is assigned to each task, and what actually ran
    AgendaPanel.tsx    today's timeline, in the right dock
    ChatPanel.tsx      the agent; proposals render as approval cards
    SyncListener.tsx   SSE -> query invalidation, and the live sync state
  hooks/useApi.ts      every query and mutation, one file
  lib/api.ts           the typed client; types.ts mirrors the route shapes by hand
src-tauri/             the Rust shell and the token bridge
mockup/                the static design study this was built from
```

## The contract

`lib/types.ts` is **generated**, not hand-written. The chain is:

```
api/schemas.py   (Pydantic response models — the source of truth)
  -> openapi.json          cos internal openapi > openapi.json   # repo root
  -> lib/schema.d.ts       npm run gen                           # here
  -> lib/types.ts          named aliases over it
```

Change a response shape in Python, run both commands, and commit all three
files together so the whole contract move is one reviewable diff. A backend
rename you forget to regenerate is caught by `tests/test_openapi_contract.py`,
which fails when `openapi.json` and the code disagree.

`types.ts` exports the same names it always did, so components and `api.ts`
import exactly as before — only the definitions moved. Two types stay
hand-written and say why in the file: `ChatMessage` is UI-local state the
server has no concept of, and `ScopeSource`/`ScopeKind` are deliberately
narrower than the wire type, which is a plain string the backend validates.

This replaced a hand-maintained `types.ts`. That version caught shape changes
someone *remembered* to mirror and could not catch a rename — TypeScript
stayed happy and it broke at runtime. It was also wrong in places nobody had
noticed: it declared `TaskHistoryEntry.old_value` as `string` when 117 of 178
real rows have it null.

## Things that will bite

**Nothing renders without `cos serve`.** Every view shows an error banner naming the
service rather than an empty state, which is deliberate: "the backend is down" and
"you have no tasks" must not look the same.

**The right dock stays mounted.** Agenda and Chat share the space and only one is
visible, so switching tabs never loses chat history or agenda scroll position.

**Calendar writes never happen here.** The UI can only *propose*; the approval and
the write are separate steps through `/approvals/{id}/approve` then `/apply`. That
boundary is enforced in the Python gate, not in this code — see `AGENTS.md`.
