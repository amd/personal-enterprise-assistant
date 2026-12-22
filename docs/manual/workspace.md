# Tasks, chat, and calendar

Use the left pane to search or browse tasks. Select a task to see its details and discuss it in the current chat. Use **Chats** to reopen an earlier conversation. Today's calendar appears on the right.

![Workspace with the task list on the left, active conversation in the center, and calendar on the right](../images/user-guide-workspace-dark.png)

## Act on a task

Each project automatically receives a random four-character ID that stays the same when you rename it. Find it under the project name in Tasks or in Settings > Projects, including projects without open tasks. Say “T123 belongs to 7K2M” or “Move T123 to 7K2M” to assign a task. Task IDs are random and independent of the project. Moving a task keeps its ID. Earlier sequential IDs still work in chat. Say “Move T123 to Unfiled” to remove the assignment.

Say “Add a note to this task” followed by the new information to keep existing notes and add a fact. Use “Update the note” to correct an existing fact.

Select a task to expand its details beneath the row. Select it again to collapse it, or select another task to switch. The conversation stays open. In the action row, select the score for the priority breakdown, Tags for the task intent, or Sources for the supporting evidence. Hover over Notes for a preview or click to keep it open. Select a note to edit it in place, then choose Save or Cancel. Task notes apply to that task, project notes apply across the project and personal notes can appear across projects. Ask “What am I waiting for?” or use a task ID to switch the focus of the conversation. Starting a new chat leaves saved task and project notes in place.

Tasks are grouped by the action you owe. A review, decision or reply can be urgent, as can work you need to do yourself. Waiting or blocked work appears after actionable work. Project matching order affects filing only.

Scores range from 1 to 99. The baseline uses source signals, intent and timing. Waiting for someone else deducts 20 points and a blocker deducts 25. A model can adjust the result by up to 15 points using the task and its relevant notes. Manual priorities take precedence.

- Choose **Done** when you finish the work.
- Choose **Project** to file it manually. Later syncs respect your choice.

Ask a public research question in the same chat. When the app searches the web, look for **Searched the web** beside the reply and follow the source links in the answer.

## Dictate a question

Click the microphone in the composer or press **Ctrl+Shift+Space** with the default shortcut. Speak, then click the microphone again to stop. Review the draft and send it when ready. The first use may download the speech model. The activity indicator shows its progress.

## Find and organize meetings

The agenda shows a short ID before each subject. Ask “Who is invited to ME123?”, “What is the design review about?” or “What starts tomorrow at 10 AM?” If several meetings match, use the ID of the occurrence you mean. Lookups use synced calendar data and your configured time zone.

Sync suggests a project for upcoming meetings. Say “Assign ME123 to project 7WZ4” or “Move ME123 to Unfiled” to override it. Filing a meeting stays local and sends no invitation.

## Review a calendar change

You can create meetings with attendees, move or cancel meetings you organize, and accept, tentatively accept or decline invitations. Give the meeting ID, subject or date and time. Check the recipient count and names before sending a cancellation. Availability checks cover your own calendar only. An unanswered tentative all-day notice from someone else does not block scheduling. If a new block has no invitees, you can approve an overlap shown on its card. A new conflict after approval requires a fresh proposal. Meetings with invitees and reschedules still require a free slot.

Ask chat to propose the change. Check the time, attendees and other details on the proposal card in chat or in **Approvals**. Select **Approve** to apply the change to Outlook or **Reject** to decline it. Typing “yes” in chat leaves the proposal pending. Use **Sync** to refresh changes you made directly in Outlook.

## Read the usage panel

Hover over **Tokens** below the calendar. **Token records** groups model calls and tokens by cloud and local models. **By task** groups the same records by activity, such as ranking or chat. A task that used both locations has two rows. Add the model calls in each location to check the totals above. Cached input is already part of input.

**Timed calls** shows how long model and tool calls took. Versions before 0.3.7 did not record call durations. Model calls from those versions can still appear in **Token records**. A dash means timing data is unavailable. A zero in **Count** means no calls of that kind were timed.

- **Inference** counts each model request. One chat turn can make several requests. Automatic retries within a request count as part of that request.
- **Tools** counts each time the agent runs a tool. Running the same search twice counts twice. The next turn counts only new calls.
- **Count** includes failed calls and calls without token records.
- **Total time** adds the time spent in calls of that kind during the selected period. It excludes gaps between calls. Two tools running together for one second each contribute two seconds, even though only one second passed. Hover over a duration for the total in milliseconds.
