# Sync and troubleshooting

Choose **Sync** to refresh your connected sources. Open **Sync History** at the bottom left to inspect a run. Check the source results before looking at the number of tasks produced. Several emails in one conversation can contribute to a single task.

If no connected source is available, sync stops before model processing and keeps your existing tasks and briefing. Open **Settings → Onboarding** to configure or reconnect a source, then sync again. A connected source that successfully returns no new items still completes a normal sync.

## How far back does each sync look?

By default, task refresh runs every **30 minutes**. Each refresh looks back over the previous **24 hours**, or **72 hours on Monday** to cover the weekend. For example, two refreshes half an hour apart usually see much of the same inbox. The app recognizes previously stored items.

**Start first sync** explicitly requests eight hours. A source with no successful fetch can receive a **30-day** initial backfill on an ordinary run. After a source succeeds, the app can reach back to its last success to catch up after missed runs, up to **14 days**. Different sources can therefore cover different periods in the same run.

## What do Teams and Jira include?

- **Teams** checks chats with activity inside the window and reads their recent messages. A busy chat can reach its history limit. When a history request fails or the overall history request allowance runs out, the connector can use just that chat's latest readable message.
- **Jira** looks for issues updated during the window where you are the assignee, reporter, or watcher. It requests up to 50 issues, newest updates first. Project keys in Settings narrow those results.

## Why does the email count look low?

“Processed 5 emails” means the Outlook connector returned five messages after filtering for that run. It counts messages the app has already seen if they still qualify. The connector reads the **Inbox** and **Sent Items**, newest first, within the sync window. Your replies and commitments help the app tell who owes the next action. Messages moved to other folders fall outside that search. Drafts, automatic replies, meeting acknowledgements, and recognized bulk senders are skipped.

The connector requests 25 messages per page and follows subsequent pages up to the run's limit. Ordinary syncs read up to 200 messages per folder and keep the newest 200 across both. Filtering happens after the limit, so a busy Inbox can use up the allowance before the app reaches older messages.

## A source or task is missing

1. Open **Sync History** and check whether that source succeeded. If sign-in failed, reopen **Settings → Onboarding** and check the affected connection.
2. Check that the relevant repository, topic, Jira project, or folder is in scope under **Settings**, then sync again. A first pass over a large folder can take several minutes.
3. Select an existing task and review its sources. Related messages may already be grouped there. Chat uses the context from the last fetch, so sync before asking about new material.

## Calendar or voice looks stale

A failed or incomplete calendar refresh preserves the last known agenda. After the next successful calendar sync, check the appointment again. For dictation, check **Settings → Voice** and the model download indicator. Once recording stops, the transcript appears in the composer for review.
