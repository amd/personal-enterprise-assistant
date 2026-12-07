# Settings and sources

Open **Settings** at the bottom left. Select a section to change what the app watches or how it appears.

- **Appearance** changes the light or dark theme and zoom. **Ctrl+Plus** and **Ctrl+Minus** adjust zoom throughout the app. **Ctrl+0** resets it. Turn on [Demo mode](demo.md) for a task overview and model activity panel.
- **Files** lets you choose local folders, including synced OneDrive folders. Enable **Index files shared with me** to include documents others shared through Microsoft 365 even when they have no local copy.
- **General** shows whether the backend is running and controls what happens when you close the app.
- **GitHub** identifies your activity by username. Add the repositories you want to watch.
- **Hacker News** watches the topics you enter. You can set a weight for each topic.
- **Jira** accepts project keys to narrow collection. With an empty list, recent issues you are assigned to, reported, or watch can appear from any project you can access.
- **Onboarding** reopens the connection screens so you can check sign-in or update credentials.
- **Projects** controls filing instructions and matching order.
- **Voice** lets you turn dictation on or off, change its shortcut, and select a speech model and backend.
- **About** shows the installed version and update controls.


## Connect Microsoft Outlook

In **Onboarding**, open the Microsoft connection. In a build configured for
personal accounts, choose **Personal Outlook.com account** to sync Outlook
mail and calendar, or **Work or school account** for your organization. Enter
the displayed device code on Microsoft's sign-in page. If you decline consent,
select **Try sign-in again** to restart the connection. Personal sign-in
supports read access to Outlook mail and calendar. Teams needs a work or
school account.

## Keep the backend running or stop it

The backend runs chat, syncs, and scheduled briefings. In an installed release,
closing the app normally leaves the backend running so scheduled work can continue.

In **Settings → General**, select **Stop backend when the app closes** if you
want to switch builds or stop background work whenever you close the app.
Development builds have this setting on by default. You can turn it off in General.

To stop the backend immediately and keep the window open, select **Stop backend**.
The status changes to **Stopped** after shutdown. Reopen the app to start the
backend again. Chat and syncs are unavailable while it is stopped.
