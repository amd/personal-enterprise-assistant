// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useState, type ReactNode } from "react";
import { GithubLogo, Kanban, Key, Newspaper, WindowsLogo } from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { authApi } from "../../lib/authApi";
import { keys, useAuthStatus, useGatewayHealth } from "../../hooks/useApi";
import { StartFirstSync, useFirstSyncPending } from "../StartFirstSync";
import { OverlayPane } from "../ui/OverlayPane";
import { Button } from "../ui/Button";
import { SkeletonLines } from "../ui/Skeleton";
import { ConnectedSummary } from "./ConnectedSummary";
import { GatewayStatus, gatewayAccount } from "./GatewayStatus";
import { ConnectionStatus } from "./ConnectionStatus";
import { GatewayStep } from "./GatewayStep";
import { GraphStep } from "./GraphStep";
import { JiraStep } from "./JiraStep";
import { PasteStep } from "./PasteStep";
import type { ConnectorAuth, CredentialKind } from "../../lib/types";

/**
 * Connecting every account, one screen at a time, without a terminal.
 *
 * **One screen per credential, not per source.** `outlook_mail`,
 * `outlook_calendar` and `teams` all sign in with `graph.token`, so a wizard
 * keyed on sources would ask for Microsoft three times and offer Teams a
 * sign-in it does not have. Each screen then fans back out to the sources
 * behind it for status -- the row's `credential` field is what makes that
 * possible without a hardcoded map here, so a seventh connector appears on
 * the right screen by virtue of declaring which credential it uses.
 *
 * Built on `OverlayPane` rather than `Modal`: this arrives over whatever the
 * user was doing, is narrow, and holds something mid-flight. Three things
 * `OverlayPane` deliberately does not provide are closed inside `children`
 * rather than by editing it -- autofocus (each paste field claims it),
 * scrolling (nothing here is long enough to need it), and `open` (the
 * consumer conditionally renders this, as `AlertCenter` does).
 *
 * **Nothing is done on the user's behalf.** No browser is opened on mount or
 * on changing step, nothing is auto-filled, and no credential is requested
 * from anywhere. Every outward action is behind a click.
 */

/** What every screen body is handed. */
interface StepBody {
  onConnected: () => void;
  /** This step's own credential's sources, so a screen can say who is
   * currently connected without fetching anything of its own. */
  rows: ConnectorAuth[];
}

interface Step {
  /** `CredentialKind` is generated from connectors (`ConnectorAuth["credential"]`),
   * and there is no connector that signs in with the gateway key -- it is not
   * a *source*, so inventing one just to get a type would misrepresent
   * `GET /auth/status`. Widened here instead, which also keeps `rows`'s
   * filter correct below: it yields `[]` for `"gateway"`, which is right --
   * no source reports against this credential. */
  credential: CredentialKind | "gateway";
  title: string;
  detail: string;
  /** The screen's own glyph, beside its name in the header.
   *
   * Shape, not decoration: five screens whose only difference was one bolded
   * word in a quiet second line were genuinely hard to tell apart mid-flow,
   * and a glyph is recognised before any of the text is read. Phosphor's own
   * set throughout -- no brand marks are shipped for Jira or Hacker News, and
   * inventing approximations of trademarked logos is worse than a neutral
   * glyph that says "issue board" and "news". */
  icon: typeof Key;
  /** The label on the connected summary's single action. Absent on a screen
   * that can never be SETTLED, which is the one with no credential to
   * re-connect -- see `settled` below. Signing in again and replacing a pasted
   * token are different acts, so the verb is per screen rather than shared. */
  reconnect?: string;
  /** Which non-default rule computes `settled` for this screen. Every screen
   * but one is settled by its connector rows (the rule documented in detail
   * below); the gateway screen has no rows at all, so it needs its own
   * signal -- `useGatewayHealth().data?.state === "ok"`. A discriminant
   * rather than a second boolean field, because the two must never both
   * apply to one screen, and a discriminant makes that the only option. */
  settledBy?: "gateway";
  /** An options object rather than positional arguments, and deliberately so:
   * the two things a body needs today are both about *this* screen's state,
   * and a third will be too. A positional tuple takes the third one silently
   * -- every call site still compiles, and the one that forgot it passes
   * `undefined` -- which is how a two-argument contract becomes a
   * four-argument one nobody can read. */
  body: (opts: StepBody) => ReactNode;
}

const GITHUB_TOKEN_URL = "https://github.com/settings/personal-access-tokens";
/** The long version of GitHub's help, which did not fit on the screen. The
 * permissions page rather than the token-management one: what a fine-grained
 * token must grant is the part that was cut. */
const GITHUB_PERMISSIONS_URL =
  "https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens";
// Jira's token sources and endpoint now live in `JiraStep.tsx`, which owns
// the choice between them. A claim that used to stand here is retracted
// rather than deleted, because it is the kind a reader re-derives: it said
// Xilinx Jira "issues a credential for an on-prem server most accounts here
// cannot reach at all". That server is reachable -- `xilinx_atlassian`, on
// the same MCP platform as `cloud_atlassian` -- and for anyone whose issues
// are in it, the Cloud-only screen this comment justified was itself the bug.

const STEPS: Step[] = [
  {
    // First, deliberately, ahead of Microsoft -- not just another credential
    // tacked onto the front. Without this key every cloud-routed stage (rank,
    // narrate, chat) has no model to call, so it is the one credential whose
    // absence makes the rest of onboarding produce an app that fetches mail,
    // calendar and Teams and then does nothing with any of it.
    credential: "gateway",
    title: "LLM gateway",
    icon: Key,
    detail: "The key every cloud-routed model call is served through.",
    reconnect: "Manage keys",
    settledBy: "gateway",
    body: ({ onConnected }) => <GatewayStep onConnected={onConnected} />,
  },
  {
    credential: "graph",
    title: "Microsoft",
    icon: WindowsLogo,
    detail: "Mail, calendar and Teams, from one sign-in.",
    reconnect: "Sign in again",
    body: ({ onConnected, rows }) => (
      <GraphStep
        onConnected={onConnected}
        // Always forced, without exception -- see the spec's Microsoft
        // section. Unforced, the route short-circuits on the presence check
        // `is_authenticated()` and answers `{already: true}`, and `GraphStep`
        // then renders its own "Signed in" panel. That is wrong in both
        // situations the wizard mounts this step: after a re-connect click it
        // hands the user a second re-connect button, and on a *dead*
        // credential -- which the presence check still reads as present -- it
        // announces "Signed in" over a token that cannot fetch a single mail.
        force
        // Any of the three Graph sources carries the signed-in identity;
        // mail and calendar report the UPN, Teams reports "teams".
        connectedAs={rows.find((row) => row.account?.includes("@"))?.account ?? undefined}
      />
    ),
  },
  {
    credential: "github",
    title: "GitHub",
    icon: GithubLogo,
    detail: "Pull requests and issues on the repositories you watch.",
    reconnect: "Replace the token",
    body: ({ onConnected }) => (
      <PasteStep
        sourceUrl={GITHUB_TOKEN_URL}
        sourceLabel="Create a token on GitHub"
        obtainLabel="Create a fine-grained token on GitHub"
        pasteLabel="Paste it here"
        fields={[
          {
            name: "token",
            label: "Personal access token",
            placeholder: "github_pat_…",
          },
        ]}
        help={
          <ul className="space-y-1 list-disc pl-4">
            <li>Public repositories: no permissions.</li>
            <li>
              Private: select the repository, then read on <strong>Metadata</strong>,{" "}
              <strong>Issues</strong>, <strong>Pull requests</strong>.
            </li>
          </ul>
        }
        // The 404-looks-like-"no such repository" trap is the first thing a
        // reader hits when those permissions are missing, and it is the first
        // thing cut by a one-line budget. It lives behind this link, and in
        // issue #28.
        moreInfoUrl={GITHUB_PERMISSIONS_URL}
        save={authApi.github}
        onConnected={onConnected}
      />
    ),
  },
  {
    credential: "jira",
    title: "Jira",
    icon: Kanban,
    detail: "Issues assigned to you, and the ones you are watching.",
    reconnect: "Replace the token",
    // Its own component because this screen has to ask a question first --
    // which Jira -- and the answer changes the token source, the fields and
    // the endpoint together. See `JiraStep.tsx` for why assuming one answer
    // was wrong in both directions.
    body: ({ onConnected }) => <JiraStep onConnected={onConnected} />,
  },
  {
    credential: "none",
    title: "Hacker News",
    icon: Newspaper,
    detail: "Nothing to sign in to.",
    // No `reconnect`, because there is nothing to re-connect. See `settled`.
    // Deliberately not numbered. Inventing a "step 1" for a screen with no
    // action makes the one screen that needs nothing look like the others.
    body: () => (
      <p className="text-sm text-zinc-600 dark:text-ink-secondary leading-6">
        Nothing to do here — Hacker News is read anonymously. Which topics it watches is
        a setting rather than a sign-in; choose them in Settings.
      </p>
    ),
  },
];

/**
 * Who to name in the summary.
 *
 * The UPN first, because all three Graph sources carry an identity and only
 * mail and calendar carry the address -- Teams reports the literal "teams",
 * which is not an account anyone recognises as theirs. Then whatever the first
 * row with an account says, which is the login on GitHub and Jira. Then
 * nothing: a screen with no account named is a thing `ConnectedSummary` says
 * plainly rather than a gap to fill.
 */
function accountOf(rows: ConnectorAuth[]): string | null {
  return (
    rows.find((row) => row.account?.includes("@"))?.account ??
    rows.find((row) => row.account)?.account ??
    null
  );
}

/**
 * Which connector this screen is for, said loudly enough to be seen.
 *
 * The complaint this answers: with the name as one bolded word in the pane's
 * grey `detail` line, under a `text-base` "Onboarding" that never changed,
 * the only text that differed between screens was the quietest on them. A
 * user paging through had to hunt for it.
 *
 * Three things carry it now, in descending order of how fast they are read:
 * the **glyph**, which needs no reading at all; the **name** at `text-xl`,
 * the largest type in the pane and the only thing larger than the pane's own
 * title; and the eyebrow's count, which answers "how much is left".
 *
 * **The glyph tile is zinc, not accent.** Every AMD accent fails the text
 * contrast bar on white (`docs/design_language.md`), and a tinted tile large
 * enough to be seen is exactly where that gets reached for. The neutral ramp
 * is doing the work here and the glyph is doing the identifying.
 */
function ScreenHeader({
  step,
  index,
  total,
}: {
  step: Step;
  index: number;
  total: number;
}) {
  const Glyph = step.icon;
  return (
    <div className="flex items-start gap-3.5 border-b border-zinc-200 dark:border-separator pb-5">
      <div className="shrink-0 mt-0.5 flex h-11 w-11 items-center justify-center rounded-lg bg-zinc-100 dark:bg-surface-hover text-zinc-700 dark:text-ink-primary">
        <Glyph size={22} />
      </div>
      <div className="min-w-0">
        <p className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-ink-secondary">
          {/* "Screen", not "Step": each screen numbers its own steps, and two
              different things called "Step 2" on one screen is worse than a
              slightly unusual word. */}
          Screen {index + 1} of {total}
        </p>
        <h3 className="text-xl font-semibold tracking-tight leading-tight mt-0.5">
          {step.title}
        </h3>
        <p className="text-sm text-zinc-500 dark:text-ink-secondary mt-1 leading-6">
          {step.detail}
        </p>
      </div>
    </div>
  );
}

export function ConnectWizard({
  onClose,
  initialStep = 0,
  inline = false,
}: {
  onClose?: () => void;
  /** Which screen to open on. The auto-open gate reads `GET
   * /auth/gateway/health` and `GET /auth/graph/health` before this component
   * ever mounts, and wants to land on whichever of the two actually tripped
   * -- gateway `needs_key` beats a Graph `expired`, so a seeded index is the
   * only way to open past screen 2 (Microsoft) without a user click. */
  initialStep?: number;
  /** Render as a Settings section instead of an overlay. */
  inline?: boolean;
}) {
  const [index, setIndex] = useState(initialStep);
  const client = useQueryClient();
  const { data, isLoading } = useAuthStatus();
  const gatewayHealth = useGatewayHealth();
  const firstSyncPending = useFirstSyncPending();
  // Which screens the user has opened by hand, keyed by index. Per screen, and
  // only as long as the wizard is open: closing and reopening returns every
  // screen to whatever `/auth/status` says, which is the one source of truth
  // this component has.
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  const step = STEPS[index];
  const last = index === STEPS.length - 1;

  // Re-reads the status rows after a successful sign-in, so the screen the
  // user is on stops saying "not connected" about something that now is.
  //
  // **It also latches the screen open**, and that is not incidental. A
  // successful paste leaves a receipt on screen ("Saved N characters...");
  // saving invalidates the server's own cache, so the refetch below pays a
  // full cold sweep, and React Query serves the previous rows throughout it.
  // Without the latch the receipt paints, sits there for the length of that
  // sweep, and is then replaced by the summary with no action of the user's.
  // Painting an acknowledgement and silently retracting it is worse than never
  // painting one -- the receipt confirms the *act*, the summary confirms the
  // *state*, and someone who has just pasted a token wants the former.
  const refresh = useCallback(() => {
    setExpanded((at) => ({ ...at, [index]: true }));
    void client.invalidateQueries({ queryKey: keys.authStatus });
    // And the Microsoft session-health answer, which is stickily `expired`
    // for exactly the user who has just fixed it. The auto-open gate keeps
    // the wizard open regardless, but reads this on close: a stale `expired`
    // there would be recorded as a dismissal and suppress the next real one.
    void client.invalidateQueries({ queryKey: keys.graphHealth });
  }, [client, index]);

  /** Close. **Never** starts a sync (#168).
   *
   * It used to, whenever something had been connected -- and the inline
   * Settings variant did the same on unmount. That ran a full pass over
   * whatever happened to be connected at that moment, which on a fresh
   * install is a half-configured account set, and it spent model tokens on a
   * run the user never asked for. A fresh install now waits for the user:
   * the last screen, and the empty home stream, offer **Start first sync**
   * (`StartFirstSync`) until they take it, and the scheduler stays idle
   * until then too. */
  const close = useCallback(() => {
    onClose?.();
  }, [onClose]);

  const rows: ConnectorAuth[] = (data ?? []).filter(
    (row) => row.credential === step.credential,
  );

  /**
   * Is this screen connected enough to put its form away?
   *
   * **The governing rule is that SETTLED requires positive evidence of a live
   * credential; absence of bad news is not evidence.** Three separate defects
   * were found that each satisfied a looser wording while proving nothing, and
   * every clause here closes one of them. Apply the rule to any future change
   * rather than re-deriving it from the clauses.
   *
   * - **`credential !== "none"`.** Hacker News returns `ok` with
   *   `account: "public"` and no remedy because there is nothing to
   *   authenticate (`connectors/hackernews.py:77`). Without this it satisfies
   *   the test vacuously and offers to re-connect a credential that does not
   *   exist. `credential` has no default on the connector protocol
   *   (`connectors/base.py:223`), so `"none"` is always a deliberate
   *   declaration and can never be inherited by accident.
   *
   * - **`rows.length > 0`.** `[].every(...)` is `true`, and `rows` is `[]`
   *   while the query is loading and on error -- so a bare `every` reports
   *   "connected", with no account to name, over a status never received.
   *
   * - **`!row.remedy`, not just the state.** `state: "ok"` does not mean
   *   "nothing more to say": GitHub answers `ok` with `account: "anonymous"`
   *   and the single most important sentence on the screen as its remedy
   *   (`connectors/github.py:105-114`). Collapsing on state alone would hide
   *   exactly that advice behind a "connected" summary.
   *
   * - **`|| state === "unavailable"`.** Teams rides an API Microsoft does not
   *   support and is expected to break; every Teams failure becomes
   *   `UNAVAILABLE` rather than an exception, so it is a *steady state*, not a
   *   fault. A naive "every row must be ok" makes the Microsoft screen
   *   permanently UNSETTLED the moment Teams degrades -- a sign-in form,
   *   forever, to a user whose mail and calendar work perfectly.
   *
   * **The `every` must not be relaxed to `some`.** Once `unavailable` is
   * excluded the tempting simplification is to require any row to be `ok`.
   * That is wrong: `SkypeClient.session()` returns a cached token with no
   * network call while its stored expiry is in the future
   * (`integrations/teams/skype_client.py:74-81`), so under `some` a
   * stale-but-unexpired skype cache would settle the screen over a dead Graph
   * token. Under `every` it cannot -- a revoked session renders `teams: ok`
   * beside `outlook_mail: expired`, and `expired` is neither.
   *
   * Unresolved, errored and not-connected are deliberately one case. There is
   * no third state: we cannot tell you that you are connected, so here is the
   * form. The in-flight cue is the footer's own skeleton, which already
   * exists.
   */
  // The gateway screen has no rows to apply the rule below to -- there is no
  // connector that signs in with it -- so it gets its own signal rather than
  // being forced through `rows.every(...)`, which `[].every` would satisfy
  // vacuously the moment the health query returned anything at all. Every
  // other screen's rule is untouched; this is a branch in front of it, not a
  // change to it.
  const settled =
    step.settledBy === "gateway"
      ? gatewayHealth.data?.state === "ok"
      : step.credential !== "none" &&
        rows.length > 0 &&
        rows.every(
          (row) => (row.state === "ok" && !row.remedy) || row.state === "unavailable",
        );

  const actions = (
    <>
      {index > 0 && (
        <Button variant="ghost" onClick={() => setIndex((at) => at - 1)}>
          Back
        </Button>
      )}
      {/* Skip and Next both advance; Skip is the one that does not imply
          anything was accomplished. On the last screen they are the same
          action, so only one is offered. Inline has no close, so no Skip/Done. */}
      {!last && !inline && (
        <Button variant="ghost" onClick={() => setIndex((at) => at + 1)}>
          Skip
        </Button>
      )}
      {/* Last screen, fresh install only: the deliberate first sync. Beside
          Done rather than replacing it, so finishing setup without syncing
          yet stays a choice. Inline too -- it has no Done, but Settings is
          where someone who closed the overlay comes back to finish. */}
      {last && <StartFirstSync onStarted={inline ? undefined : close} />}
      {!(inline && last) && (
        <Button
          variant={last && firstSyncPending ? "outline" : "primary"}
          onClick={() => (last ? close() : setIndex((at) => at + 1))}
        >
          {last ? "Done" : "Next"}
        </Button>
      )}
    </>
  );

  const content = (
    <>
      <nav
        aria-label="Onboarding"
        className="flex flex-wrap items-center justify-between gap-3 mb-5"
      >
        <div
          className="flex items-center gap-1.5"
          role="img"
          aria-label={`Screen ${index + 1} of ${STEPS.length}`}
        >
          {STEPS.map((each, at) => (
            <span
              key={each.title}
              className={`h-1.5 rounded-full transition-all ${
                at === index
                  ? "w-5 bg-zinc-700 dark:bg-ink-secondary"
                  : "w-1.5 bg-zinc-300 dark:bg-surface-hover"
              }`}
            />
          ))}
        </div>
        <div className="ml-auto flex items-center justify-end gap-2">{actions}</div>
      </nav>

      {/* One height for all five screens, so Next and Back do not resize the
          window-within-a-window. The screens genuinely differ -- GitHub is
          the tallest, Hacker News has a sentence -- so the short ones carry
          slack, top-aligned: centring the content instead would make the step
          rail wander, which is the jumping this exists to stop.

          `min()` and not a bare number, because the app's window can be 680px
          tall (`tauri.conf.json: minHeight`) and `OverlayPane` deliberately
          does not scroll -- a fixed height taller than the viewport clips
          silently. The reserve covers the pane's own header, footer and the
          backdrop's `p-10`. The scroll lives here rather than in
          `OverlayPane`, whose no-scrolling policy is the thing that keeps it
          different from `Modal`; this is one consumer scrolling its own
          children.

          **Only the steps scroll.** When the status block shared that scroll
          region, the boundary landed wherever the content happened to reach
          and sliced a line of text through the middle of its letterforms --
          and the line it halved was GitHub's anonymous-quota remedy, the one
          sentence on that screen a user most needs. A status row is reference
          glanced at, not an instruction acted on, so it gets reserved space
          below the fold rather than competing for it. */}
      {/* Outside the fixed-height box below, so it is never what the scroll
          boundary cuts in half: which screen you are on has to stay readable
          at any window height, and it is also the one line a reader returns
          to after paging. */}
      <ScreenHeader step={step} index={index} total={STEPS.length} />

      <div
        style={inline ? undefined : { height: "min(620px, calc(100vh - 332px))" }}
        className="flex flex-col"
      >
        {/* `min-h-0` or this never shrinks below its content and the overflow
            lands on the pane instead, which cannot scroll.

            **`overflow-y-auto` clips horizontally too.** CSS has no way to
            scroll one axis while leaving the other visible -- a non-`visible`
            value on either axis computes the other to `auto` -- so this box
            clips on all four edges, not just the bottom. The current step's
            circle draws a `ring-2 ring-offset-2` **outside** its 40px box, so
            without room for those 4px the ring's left arc is shaved flat
            against the boundary. `p-2` is 8px, deliberately not the 4px the
            ring needs exactly, and the matching `-mx-2` pulls the box back
            out so the padding buys the overhang without indenting the step
            rail away from the status block below it. The bottom half of that
            padding is why the last step's ring survives too, and 8px is also
            a better gutter for the scrollbar than the 4px it replaces. */}
        {/* Summary or form, never both, and the body is **not rendered** in
            the collapsed case rather than merely hidden. On Microsoft that is
            the difference between a mounted `GraphStep` and an unmounted one,
            and `GraphStep` POSTs `/auth/graph/start` from a mount effect --
            so keeping it mounted behind a collapsed summary would make an
            unprompted write to a credential endpoint every time the user
            merely *looks* at the screen.

            `step.reconnect` reads as the type guard it is: a screen with no
            label for the action has no summary to show. It is undefined on
            exactly the screen `settled`'s `credential !== "none"` already
            excludes, and that overlap is **deliberate, not dead code**. The
            two are one rule expressed twice because TypeScript cannot carry a
            narrowing through a boolean -- `settled` being true says nothing to
            the compiler about which member of the union `step` is, so the use
            site has to re-establish it. Measured: deleting the clause from
            `settled` leaves every test passing, precisely because this guard
            still holds the line. Delete neither. */}
        <div className="flex-1 min-h-0 overflow-y-auto -mx-2 p-2">
          {settled && !expanded[index] && step.reconnect ? (
            <ConnectedSummary
              // The gateway has no account to report -- see `gatewayAccount`.
              account={
                step.settledBy === "gateway"
                  ? gatewayAccount(gatewayHealth.data?.providers)
                  : accountOf(rows)
              }
              accountVerb={step.settledBy === "gateway" ? "keys from" : undefined}
              action={step.reconnect}
              onReconnect={() => setExpanded((at) => ({ ...at, [index]: true }))}
            />
          ) : (
            step.body({ onConnected: refresh, rows })
          )}
        </div>

        <div className="shrink-0 border-t border-zinc-200 dark:border-separator mt-6 pt-5 space-y-4">
          {/* A skeleton rather than a spinner, and a generous timeout behind
              it: `/auth/status` makes a live network call for five of six
              connectors, serially, so it is genuinely slow and stays slow. */}
          {/* The gateway screen's `rows` is `[]` by construction, and
              `ConnectionStatus` renders nothing for an empty list -- so this
              footer was blank on exactly the screen whose state is least
              obvious from the body above it. `GatewayStatus` answers the same
              question from the health route instead. */}
          {isLoading ? (
            <SkeletonLines count={2} />
          ) : step.settledBy === "gateway" ? (
            <GatewayStatus providers={gatewayHealth.data?.providers ?? []} />
          ) : (
            <ConnectionStatus rows={rows} />
          )}

        </div>
      </div>
    </>
  );

  if (inline) {
    return <div>{content}</div>;
  }

  return (
    <OverlayPane
      // Constant across screens; `ScreenHeader` names the connector.
      title="Onboarding"
      onClose={close}
      // Wider than `OverlayPane`'s default, which is sized for a one-line
      // notification. Numbered steps each carry a control, and at 420 the
      // labels wrapped onto three lines apiece. Only this consumer is
      // widened -- the default still suits `AlertCenter`.
      width={560}
    >
      <div className="pb-5">{content}</div>
    </OverlayPane>
  );
}
