# Using Chief of Staff

[Documentation](README.md)

The app turns recent work from your connected sources into a prioritized task list. Select a task to open its chat and see the evidence behind it.

![Dark-mode workspace with the task list, active task chat, and calendar](images/user-guide-workspace-dark.png)

*Screenshots: dark mode, 1280 × 1024, fictional example data. Click an image for full size.*

## Find your way around

- **Left — Tasks.** Search or browse open tasks by project and intent. Select a row to open its chat. Use the chevrons to collapse or restore the task pane.
- **Center — Chat.** Ask about the active task, its source, or your day. The conversation stays with that task when you switch tasks.
- **Right — Calendar.** See today's agenda. Calendar changes proposed in chat must be reviewed in **Approvals** before they reach Outlook.
- **Bottom left — Sync History, Settings, and Help.** Check past runs, adjust appearance and sources, or open the [illustrated manual](app_manual.md). **Approvals** appears when a calendar change is waiting for you.

If you delete an appointment in Outlook, **Sync** removes its block once Outlook confirms the deletion. A failed or incomplete calendar refresh keeps the last known agenda rather than treating missing appointments as deleted.

Sync also refreshes cached appointments moved beyond the upcoming two-week window, so they no longer occupy their old slots. Previously synced appointments you decline are hidden once Outlook reports the declined response; canceled appointments remain marked as canceled.

## Work through a task

1. Select a task in the left pane.
2. Review **Active task** in the chat stream for its summary, priority signals, and source evidence.
3. Ask a question in the composer, such as “What is this waiting on?” or “Summarize the source.”
4. Use the task card to mark it **Done** or move it to a project.

Tasks are actionable follow-ups extracted from your connected work—not a second inbox. Sync refreshes them without creating duplicates or overwriting your task changes. Chat can explain tasks and help with planning; use the task card for task changes.

**“This task” means the selected task.** Switching to another task opens that task's conversation; switching back brings its conversation back. Chat uses the stored source context, not a fresh fetch on every question. Use **Sync** to refresh your connected work.

Use **Done** and **Project** in the task card. A manually chosen project stays chosen on later syncs; **Let the model decide** releases that choice.

## Dictate a message

1. Click the microphone in the chat box, or press **Ctrl+Shift+Space**.
2. Speak, then click the microphone again to stop. Your words appear as a draft.
3. Check or edit the draft, then send it as usual.

Dictation never sends a message by itself and never types into other apps. The first
time, the speech model may need to download; the activity indicator at the top right
shows progress, and the microphone starts once it's ready. Click the microphone again
to cancel while it waits. Change the shortcut or turn dictation off in
**Settings → Voice**.

## Choose what each source watches

Open **Settings** to tell each source what to follow:

- **GitHub:** your username and the repositories you care about.
- **Hacker News:** topics, with an optional weight.
- **Jira:** leave empty for every project you can see, or add project keys.
- **Files:** folders of documents to include in search. The first pass scans the folders and extracts searchable text from supported
  files. Later passes check for changes. These files are available as evidence in chat.

Mail, Calendar and Teams need no setup beyond signing in.

## Organize your work

[Create a project](projects.md) · [Move tasks between projects](task_projects.md) · [Improve automatic matching](project_instructions.md)

For the alternate, at-a-glance layout, see [Demo mode](demo_mode.md).

## Export weekly token usage

Open the **Tokens** hover beneath **Jobs**, then select **Export CSV**. You can also reach Tokens with the keyboard and press Tab to reach the export button. The app saves the file in your Downloads folder and shows its path.

Each export covers the most recently completed Monday–Sunday week in UTC. The CSV records the inclusive `week_start` and exclusive `week_end_exclusive`, so exports from different time zones use the same reporting period. The hover's figures keep their displayed local date range.

The CSV contains exact counts from this app's usage ledger, grouped by job and recorded local or cloud placement. Each row carries the following measures.

| Column | Meaning |
| --- | --- |
| `units` | Recorded units of work. A chat turn is one unit even when it makes several calls. |
| `calls` | Recorded model calls. |
| `input_tokens` | All input tokens, including any cached input. |
| `cached_input_tokens` | The cached portion of input reported by the model. Zero can also mean the model did not report it. |
| `output_tokens` | Output tokens. |
| `total_tokens` | Input plus output. Cached input is already included. |

A week with no recorded usage has one row with empty job and placement fields and zero counts. Exports contain no account names, source text, or conversation IDs. The `source_id` identifies the local app database and stays the same across exports.

To combine files in a spreadsheet, keep one complete file for each `report_id`. Repeated exports of the same database and week share that ID. If their contents differ, keep the file with the latest `exported_at` value and replace all rows from the earlier file. Then combine the retained rows and sum the numeric columns by week, source, job, or placement. Keep `source_id` when matching a shared file to its sender. Resetting the app database creates a new source ID.
