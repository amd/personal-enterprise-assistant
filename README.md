# Personal Enterprise Assistant

A desktop assistant for Windows and Apple silicon Macs that turns mail, calendar events, Teams messages, Jira issues,
GitHub activity and Hacker News stories into a prioritized task list. You can chat
about tasks using local models or a model gateway configured for your deployment.

[Explore the user manual](docs/manual/overview.md) for an overview of the app and a guide to your first sync.

## Install

1. Run the Personal Enterprise Assistant MSI on Windows 11. On a Mac with Apple silicon and macOS 26, open the disk image and [follow the Mac steps](docs/install.md#install-on-a-mac).
2. Open **Settings → Onboarding**. A standard installation supports Gmail, GitHub, Jira Cloud and Hacker News. Outlook.com appears in the list, but personal sign-in is unavailable. Your organization can enable Microsoft work or school accounts through a [deployment profile](docs/deployment_profiles.md).
3. Select **Start first sync**. If your organization supplies a gateway, its onboarding
   screen shows how to connect it. For local model setup, see the [getting started guide](docs/manual/start.md).

The full steps, including updates and uninstalling, are in
**[Install Personal Enterprise Assistant](docs/install.md)**.

## Plan your day

[![Personal Enterprise Assistant in dark mode: tasks on the left, the active task and chat in the center, and today's calendar on the right](docs/images/user-guide-workspace-dark.png)](docs/user_guide.md)

**Left: choose a task. Center: understand it and chat about it. Right: see your day.**

- **Prioritized tasks.** Follow-ups drawn from your connected work, each with the
  evidence behind it. [Mark tasks done or chat about them](docs/user_guide.md#work-through-a-task).
- **Projects.** [Group your work](docs/projects.md), [move tasks between projects](docs/task_projects.md),
  and [teach the app where new tasks belong](docs/project_instructions.md).
- **Calendar.** See today's agenda. Changes suggested in chat
  [wait for your approval](docs/user_guide.md#find-your-way-around) before they reach Outlook.
- **Dictation.** [Speak a chat message](docs/user_guide.md#dictate-a-message), check it, then send.
- **Public web search.** With a supported gateway, [ask a public research question in chat](docs/web_search.md) and follow the sources in the reply.
- **Models.** In **Settings → Models**, choose Private, Balanced or Turbo and
  customize the model for each job. The same profiles are available in [Demo mode](docs/demo_mode.md).

## Documentation

- [Install](docs/install.md)
- [Connect the LLM Gateway](docs/LLM_gateway_setup.md) · [Connect Microsoft and Teams](docs/teams_setup.md)
- [Using Personal Enterprise Assistant](docs/user_guide.md)
- [All documentation](docs/README.md)

## For developers

Read [Contributing](CONTRIBUTING.md) to design a change, test it and open a pull request.

Building from source, the `cos` command line, model routing and the cloud provider
setup are covered in the [developer documentation](docs/README.md#for-developers),
starting with [Developer setup](docs/developer/development.md).
