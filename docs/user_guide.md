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
2. When you see **Recording**, speak and click the microphone again to stop. The speech model loads in the background while you speak.
3. Review the transcript in your draft and send it when ready.

If the speech model is still loading when you stop, the microphone closes and the recording waits for the model. Check progress at the top right. If preparation or transcription fails, retry without repeating yourself or discard the recording. Press **Esc** to cancel.

Dictation inserts the speech model’s words directly into the draft. It never sends a message or types into another app. Change the shortcut or turn dictation off in **Settings → Voice**.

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

Open **Tokens** beneath **Jobs** and select **Export to Excel** at the right of the heading. From the keyboard, focus Tokens and press Tab to reach the icon. File Explorer selects the saved Excel workbook in Downloads.

Each sheet contains a filterable Excel table. **By task** follows the Tokens panel. Each task has one row per location with recorded usage, in the same order as the panel. Filter **Location** to Cloud or Local to compare the sums with **Token records**. **Tokens** is Input plus Output. Cached input is already included in Input.

The **Timed calls** sheet lists Inference and Tools separately. The table is empty when there are no measurements. Count includes failures. Total time is the sum of invocation durations in milliseconds. Some requests lack token records or timing measurements, so the two sheets can have different counts.

Both sheets cover the seven calendar days shown in Tokens through the time of export. Start and end dates are inclusive. Exported at is in UTC. The code immediately after the start date in the filename identifies the same database and reporting period across repeated exports. Keep the latest workbook for each code and avoid summing overlapping periods from the same source.
