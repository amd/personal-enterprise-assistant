# Settings and sources

Open **Settings** at the bottom left. **About** shows the account running the local service. Connected mailboxes can use separate accounts. Select a section to change what the app watches or how it appears.

- **Appearance** changes the light or dark theme and zoom. **Ctrl+Plus** and **Ctrl+Minus** adjust zoom throughout the app. **Ctrl+0** resets it. Turn on [Demo mode](demo.md) for a task overview and model activity panel.
- **Files** lets you choose local folders, including synced OneDrive folders. Enable **Index files shared with me** to include documents others shared through Microsoft 365 even when they have no local copy.
- **General** shows whether the backend is running and controls what happens when you close the app.
- **GitHub** identifies your activity by username. Add the repositories you want to watch.
- **Hacker News** watches the topics you enter. You can set a weight for each topic.
- **Jira** accepts project keys to narrow collection. With an empty list, recent issues you are assigned to, reported, or watch can appear from any project you can access.
- **Models** shows which model handles each job in the selected routing profile. Choose **Private**, **Balanced**, or **Turbo** to switch. Settings stays open while the jobs update.
- **Onboarding** reopens the connection screens so you can check sign-in or update credentials.
- **Projects** controls filing instructions and matching order.
- **Voice** lets you turn dictation on or off, change its shortcut, and select a speech model and backend.
- **About** shows the installed version and update controls.


## Customize a routing profile

Open **Settings → Models** and select a profile. Your installation can supply different starting models for **Private**, **Balanced** and **Turbo**. Without supplied defaults, all three profiles start with the local `Qwen3-8B-GGUF` model for every job.

Open a job’s model picker and type any part of the model name to filter the list. Use the arrow keys and **Enter** to choose a result. Use **Reset** beside a customized job to stage its profile default. You can edit several jobs before choosing **Save** at the top or bottom of the job list, or choose **Discard** to clear that profile’s pending edits. While Models is open, switching profiles keeps each profile’s pending edits available when you switch back.

If a job fails to save, its row shows the reason and keeps the edit available for retry. Jobs that saved successfully keep their new settings. Each profile keeps its own saved choices. Dictation uses the speech model selected in **Settings → Voice**.

The app remembers your selected profile after a restart and uses it for scheduled work. Updated installation defaults apply to jobs you have not customized when you select the profile again or restart the service. If a supplied model needs a gateway connection or is unavailable, Models identifies the affected job. Verify the connection in **Settings → Onboarding** or choose an available model, then retry the profile.

## Connect mail accounts

In **Settings → Onboarding**, open **Microsoft → Work or school account** to connect Outlook mail, calendar and Teams. Personal Outlook.com accounts are currently unsupported.

For a personal Gmail inbox, open **Google → Personal Gmail**. Turn on **2-Step Verification** in your Google Account, then select **Open Google app passwords** and create a password for Personal Enterprise Assistant. Enter your Gmail address and that app password, then select **Connect Gmail**. The app checks the IMAP connection before saving it. After verification, the next sync includes your Gmail inbox. To replace the password, reopen this screen and choose **Update app password**. Google Workspace is currently unsupported. [Google app password help](https://support.google.com/accounts/answer/185833)

## Keep the backend running or stop it

The backend runs chat, syncs, and scheduled briefings. In an installed release,
closing the app normally leaves the backend running so scheduled work can continue.

In **Settings → General**, select **Stop backend when the app closes** if you
want to switch builds or stop background work whenever you close the app.
Development builds have this setting on by default. You can turn it off in General.

To stop the backend immediately and keep the window open, select **Stop backend**.
The status changes to **Stopped** after shutdown. Reopen the app to start the
backend again. Chat and syncs are unavailable while it is stopped.
