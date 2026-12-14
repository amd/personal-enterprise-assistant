# Tasks, chat, and calendar

Use the left pane to search or browse tasks. Selecting a task opens its conversation in the center. Today's calendar appears on the right.

![Workspace with the task list on the left, active conversation in the center, and calendar on the right](../images/user-guide-workspace-dark.png)

## Act on a task

Open the **Active task** card to read the summary and follow its source evidence. Ask “What am I waiting for?” in the composer to explore the stored context. Switching tasks switches conversations. Returning to a task brings its conversation back.

- Choose **Done** when you finish the work.
- Choose **Project** to file it manually. Later syncs respect your choice.

Ask a public research question in the same chat. When the app searches the web, look for **Searched the web** beside the reply and follow the source links in the answer.

## Dictate a question

Click the microphone in the composer or press **Ctrl+Shift+Space** with the default shortcut. Speak, then click the microphone again to stop. Review the draft and send it when ready. The first use may download the speech model. The activity indicator shows its progress.

## Review a calendar change

Ask chat to propose the change. When **Approvals** appears, open it and check the proposed time, attendees, and other details before approving. Approval applies the change to Outlook. Use **Sync** to refresh changes you made directly in Outlook.

## Read the usage panel

Hover over **Tokens** below the calendar. **Token records** groups model calls and tokens by cloud and local models. **By task** groups the same records by activity, such as ranking or chat. A task that used both locations has two rows. Add the model calls in each location to check the totals above. Cached input is already part of input.

**Timed calls** lists model and tool calls with recorded durations. Hover over the heading to see how many stages have timing data. Older stages can have token records without call timings, so the two call counts can differ. A dash means the measurement is unavailable. A zero in **Count** means no calls of that kind ran in the measured stages.

- **Inference** counts each model request. One chat turn can make several requests. Automatic retries within a request count as part of that request.
- **Tools** counts each time the agent runs a tool. Running the same search twice counts twice. The next turn counts only new calls.
- **Count** includes failed calls and calls without token records.
- **Total time** adds the time spent in calls of that kind across the measured stages. It excludes gaps between calls. Two tools running together for one second each contribute two seconds, even though only one second passed. Hover over a duration for the total in milliseconds.
