# Chief of Staff

A Windows desktop assistant that prepares your workday. It reads your Outlook mail and
calendar, Microsoft Teams, Jira, GitHub and Hacker News, turns them into a prioritized
task list, and lets you chat about any task — using local models on your PC and AMD's
cloud models.

> **AMD internal.** Not for distribution outside AMD. It reads your real mailbox,
> calendar and Teams messages, and keeps everything it stores on your PC.

[Explore the user manual](docs/manual/overview.md) for an overview of the app and a guide to your first sync.

## Install

1. Get a personal **AMD LLM Gateway key** at
   [llm.amd.com/key-management](https://llm.amd.com/key-management).
2. Download the MSI, then double-click it and follow setup.
3. Open the app and follow onboarding: paste the gateway key, sign in to Microsoft,
   then connect GitHub, Jira and Hacker News if you use them.
4. Choose **Start first sync**.

The full steps, including updates and uninstalling, are in
**[Install Chief of Staff](docs/install.md)**.

## Plan your day

[![Chief of Staff in dark mode: tasks on the left, the active task and chat in the center, and today's calendar on the right](docs/images/user-guide-workspace-dark.png)](docs/user_guide.md)

**Left: choose a task. Center: understand it and chat about it. Right: see your day.**

- **Prioritized tasks.** Follow-ups drawn from your connected work, each with the
  evidence behind it. [Mark tasks done or chat about them](docs/user_guide.md#work-through-a-task).
- **Projects.** [Group your work](docs/projects.md), [move tasks between projects](docs/task_projects.md),
  and [teach the app where new tasks belong](docs/project_instructions.md).
- **Calendar.** See today's agenda. Changes suggested in chat
  [wait for your approval](docs/user_guide.md#find-your-way-around) before they reach Outlook.
- **Dictation.** [Speak a chat message](docs/user_guide.md#dictate-a-message), check it, then send.
- **Public web search.** [Ask in chat](docs/web_search.md): public research automatically uses the web, with source links and a small status on the reply.
- **Demo mode.** [See which model handles each job](docs/demo_mode.md), and switch
  between Private, Balanced and Turbo.

## Documentation

- [Install](docs/install.md)
- [Connect the LLM Gateway](docs/LLM_gateway_setup.md) · [Connect Microsoft and Teams](docs/teams_setup.md)
- [Using Chief of Staff](docs/user_guide.md)
- [All documentation](docs/README.md)

## For developers

Building from source, the `cos` command line, model routing and the cloud provider
setup are covered in the [developer documentation](docs/README.md#for-developers),
starting with [Developer setup](docs/developer/development.md).
