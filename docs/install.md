# Install Personal Enterprise Assistant

[Documentation](https://github.com/amd/chief-of-staff/blob/main/docs/README.md) / Install

Personal Enterprise Assistant stores synced work data on your PC. The model assignments determine which
requests go to a remote service. See [Where your data goes](#where-your-data-goes).

Reading this from the install package? The other guides it links to are in the
[online documentation](https://github.com/amd/chief-of-staff/tree/main/docs).

## Before you start

You need:

- **Windows 11**, or a **Mac with Apple silicon and macOS 26** or later.
- **A work or school Microsoft account** if you plan to connect Microsoft.
- **About 8 GB of free space** for the local models, which download the first time
  they're used.
- **A gateway key** if your deployment includes a model gateway and you plan to use it. Follow the instructions on its onboarding screen.

No developer tools are needed. The MSI includes Python, the backend and
Lemonade. Windows 11 normally includes the required Edge WebView2 Runtime; if MSI
reports that it is missing, install or repair WebView2 and run the MSI again.
Local models and their hardware backends can require first-use downloads.

## 1. Run the installer

1. Download the versioned **MSI** from the repository's **Releases** page.
2. Double-click it and follow setup. No ZIP extraction or terminal is needed.
3. Windows may show an unknown-publisher or SmartScreen prompt because Windows
   certificate signing is not enabled for this preview.

When installation begins, setup automatically closes the installed Personal Enterprise Assistant
app and stops its background processes before replacing files. This also applies
to silent installs and in-app updates. Cancelling before installation begins leaves
the app running. If setup cannot close the app, it stops with an error so you can
close Personal Enterprise Assistant and run setup again.
Setup automatically removes the default per-user 0.1.30 PREVIEW desktop app
before installing the current version. Leave **Clear existing app data and settings** unchecked
to keep the old database and saved sign-ins.

The installer installs the desktop app, its private runtime, the local model server
and a background service for your Windows account. It normally needs no admin
rights. It takes a few minutes and is safe to run again after an interrupted setup.
With `COS_VERBOSE=2`, installer diagnostics are under `%LOCALAPPDATA%\ChiefOfStaff\logs\install-*.log`.

New installations default to `%LOCALAPPDATA%\Chief of Staff` for application files.
Persistent data remains in `%LOCALAPPDATA%\ChiefOfStaff`, so uninstalling the
application keeps your data. There is no separate Preview installation channel.

**Already installed in `Chief of Staff - PREVIEW`?** Uninstall an older EXE first
only if setup asks you to. For an existing MSI installation in
the default Preview folder, both the downloaded MSI and **Install and restart**
automatically move the application to `%LOCALAPPDATA%\Chief of Staff`. Windows
Installer uninstalls the old MSI, then clears both default application folders,
including leftover files, before installing the new copy. Custom installation
locations are preserved. On the first page after Welcome, manual setup offers
**Clear existing app data and settings**. Leave it unchecked to keep your data.
Selecting it resets app preferences, recycles previous work data, and removes
locally saved sign-ins and API keys for the current Windows user. You will need
to reconnect any accounts that used those credentials. In-app updates keep your
data and credentials automatically. When you reopen the same MSI,
choose **Reinstall** to replace the program files in one run. **Remove** finishes
with the application uninstalled. Both choices offer the same optional reset.

## Install on a Mac

1. Open the disk image and drag **Personal Enterprise Assistant** to **Applications**.
2. Open it from Applications. This preview is not notarized by Apple, so macOS blocks the first launch. Open **System Settings → Privacy & Security**, scroll to the message about Personal Enterprise Assistant and choose **Open Anyway**.
3. Continue with [Connect your accounts](#2-connect-your-accounts).

There is nothing else to set up. On its first launch the app starts its background service and the included Lemonade model server. Local models run on the Mac's GPU and download when they are first needed. The service also starts when you log in, so the 7am briefing is ready. macOS lists it under **System Settings → General → Login Items & Extensions**, where you can turn it off.

**To update,** quit the app, then drag the new version to Applications and replace the old one. The Mac app does not check for updates itself. Your data, sign-ins and models are kept, and the database is backed up before it changes.

**To uninstall,** choose **Stop backend** in **Settings**, quit the app and drag it to the Trash. Your data stays in `~/.local/share/ChiefOfStaff`. Delete that folder to remove your tasks, sign-ins and downloaded models.

Everywhere else in these guides, `%LOCALAPPDATA%\ChiefOfStaff` is `~/.local/share/ChiefOfStaff` on a Mac.

## 2. Connect your accounts

Open **Personal Enterprise Assistant**. Onboarding follows the list of connections configured for your deployment. You can skip any
of them and come back later from **Settings → Onboarding**.

| Screen | What you need | Guide |
|---|---|---|
| **LLM gateway** | A key issued by the configured service | [Connect the LLM Gateway](https://github.com/amd/chief-of-staff/blob/main/docs/LLM_gateway_setup.md) |
| **Outlook.com** | Skip this screen. Personal sign-in is unavailable. | — |
| **Microsoft** | A work or school account if your deployment enables this connection | [Connect Microsoft and Teams](https://github.com/amd/chief-of-staff/blob/main/docs/teams_setup.md) |
| **Personal Gmail** | A personal Gmail address and a 16-character app password | — |
| **GitHub** | A GitHub personal access token. Public repositories need no permissions; for private repositories, follow the permissions shown on the screen | — |
| **Jira** | For Jira Cloud, your site URL, account email and classic API token. For an organization-managed connection, follow the displayed instructions | — |
| **Hacker News** | Nothing. Choose topics to follow | — |

All seven jobs start with the local `Qwen3-8B-GGUF` model. Connect a gateway if
you want to assign one of its models to a job.

## 3. Choose what to watch, then sync

Mail, Calendar and Teams need no setup. For the other sources, open **Settings** and
tell the app what to follow:

- **GitHub:** your username and the repositories you care about.
- **Hacker News:** topics, such as `AMD`.
- **Files:** folders of documents you want included in search.
- **Jira:** optional. Leave it empty to include every project you can see, or add
  project keys to narrow it down.

GitHub and Hacker News fetch nothing until you add something.

Then choose **Start first sync**, either on the last onboarding screen or on the empty
home screen. The app doesn't sync until you do this. The button syncs the last eight hours. After that:

- the daily briefing is prepared at **7am**,
- tasks refresh about every **30 minutes**,
- you can choose **Sync** at any time.

Continue with [Using Personal Enterprise Assistant](https://github.com/amd/chief-of-staff/blob/main/docs/user_guide.md).

## Updating

The app checks its release repository at startup and every six hours while open.
If the repository requires sign-in, choose **Download the MSI from Releases**
in **Settings → About** after a failed check and sign in there.
When a release is available, choose **Install and restart**. You can also
check manually in **Settings → About**. Checks do not install or restart the app
without that click. If you are offline, keep using the installed version.

MSI installations receive MSI updates. Existing EXE users must migrate manually;
new releases no longer publish an EXE or ZIP.
The updater reads a version manifest from the release and verifies the downloaded
installer's integrity signature. Connecting GitHub as a work source is separate.

Updates install the desktop and backend together. Your settings, sign-ins, tasks,
chats, models and Lemonade configuration are kept. Setup stops this installation's
background processes and backs up the full current database before migrations.
Snapshots are in `%LOCALAPPDATA%\ChiefOfStaff\backup\cos-v2-before-install-*.db`.
If migration fails, restoring a compatible snapshot is a recovery operation;
the installer does not automatically downgrade the database.

**Using an older ZIP or EXE installation?** For the default per-user 0.1.30 EXE, run the MSI directly. For other older
EXE installations, uninstall the old desktop app first and then run the MSI. Your local data is
kept. Older ZIP builds do not have automatic update support.

**Upgrading from a version before 0.2.0?** That release moved to a new database. Your
old tasks, chats and briefings aren't carried over. Complete onboarding and run a
first sync to rebuild them. The old data is left in place, untouched.

## Uninstalling

Use **Windows Settings → Apps → Installed apps → Uninstall** for Personal Enterprise Assistant.
Windows Installer handles MSI removal; older EXEs have their own uninstaller. They
remove the application, shortcuts and its startup task, and stop
this installation's background processes. Your local data, credentials and
downloaded models are kept for reinstalling.

## Legacy ZIP packages

The older ZIP workflow remains available for support. If you received a
`ChiefOfStaff-<version>-preview.zip`, unzip it and run its `install.ps1` in PowerShell.
If Windows blocks the script, use:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Re-run the new ZIP package's script to update a legacy ZIP installation. The
standalone script is not needed by MSI recipients; the MSI runs its embedded
scripts automatically.

## Hardware

Personal Enterprise Assistant is built for **AMD Ryzen AI** PCs, and tested on a Ryzen AI MAX+ PRO 395.
It also installs and runs on other PCs, with two limits:

- **Dictation may not work out of the box.** In **Settings → Voice**, change
  **Speech backend** to `vulkan` or `cpu`.
- **Local models run more slowly** without the Ryzen AI NPU.

On a slower machine, open **Settings → Models**, choose a profile, and assign
cloud models to the jobs you want to run remotely. Dictation uses local speech recognition.

## Where your data goes

- Everything the app fetches, including mail and Teams messages, plus your tasks,
  briefings and chats, is stored in one file on this PC:
  `%LOCALAPPDATA%\ChiefOfStaff\cos-v2.db`.
- Connectors contact their source services to fetch updates. Cloud model calls send
  task context to the configured provider. Public web search sends the search query
  through the configured gateway. Approving a calendar change sends it to Outlook.
- Sign-ins and keys are kept in Windows Credential Manager or in a file encrypted to
  your Windows account. On a Mac they are in an encrypted file whose key is in your
  login keychain. They are never stored in the database, a config file or a log.

**Giving the PC to someone else?** Run `cos auth signout --all` in PowerShell to remove
every sign-in and key. Then delete the `%LOCALAPPDATA%\ChiefOfStaff` folder, which holds
your data.

## If something isn't working

| What you see | Try |
|---|---|
| A blank white window | Install or repair the Microsoft Edge WebView2 Runtime, then reopen the app. |
| The app opens but everything is empty | On a fresh install, connect a source and choose **Start first sync**. Open **Sync History** to check the result. |
| A source never shows anything | Check that something is selected for it in **Settings**. |
| Chat or ranking fails, but mail arrives | Check the assigned model. For local models, check that Lemonade is ready. For a configured gateway, check its account under **Settings → Onboarding**. See [gateway troubleshooting](https://github.com/amd/chief-of-staff/blob/main/docs/LLM_gateway_setup.md#if-something-does-not-work). |
| Teams or Microsoft problems | See [Microsoft troubleshooting](https://github.com/amd/chief-of-staff/blob/main/docs/teams_setup.md#reconnect-or-recover). |
| The installer reports "access denied" for a logon task | Your PC's security software blocked the background service. The app still works while it's open, but the 7am briefing won't run unless the app is open. Your IT team can allow it. |
| Install fails or the window stays blank, and support asks for a log | See [diagnostics](https://github.com/amd/chief-of-staff/blob/main/docs/diagnostics.md). Enable tracing, reproduce the issue and review the log before sharing. |

Comfortable with a terminal? The [command-line guide](https://github.com/amd/chief-of-staff/blob/main/docs/developer/command_line.md) has
`cos doctor`, which checks the whole install and names the fix for each problem.
