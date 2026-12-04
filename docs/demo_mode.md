# Demo mode

[Documentation](README.md) / [Using the app](user_guide.md) / Demo mode

Demo mode is a **layout preview**, not sample data. It continues to show your live tasks, model assignments, and usage. Review the screen before sharing it.

![Settings in dark mode with the Demo switch](images/demo-mode-setting-dark.png)

In **Settings → Appearance**, turn **Demo** on or off. The choice is saved on this device.

*Screenshots: dark mode, 1280 × 1024, fictional example data. Click an image for full size.*

## What changes

![Dark-mode Demo layout with a task overview, model activity, and calendar](images/demo-mode-layout-dark.png)

- The center adds a panel showing which models handle each job and their usage.
- The task navigation collapses; the right pane shows a read-only task overview above a smaller calendar.
- Tasks and model details are still live. Changing a model in the panel changes its assignment.

## Choose how jobs run

| Profile | Intended routing |
|---|---|
| **Private** | Keeps jobs off the public cloud; uses local/on-prem hardware. |
| **Balanced** | Splits jobs across local, Agent Hub, on-prem, and cloud endpoints. |
| **Turbo** | Routes jobs to cloud models. |

These are real assignment controls, not presentation presets. Available models determine which assignments can be applied; check any reported failure. Use a job's model picker for an individual change.

Use this layout for a day-at-a-glance overview or to explain model assignments and usage. To select a task, mark it done, or move it to a project, turn Demo off and use the task list and its details in [the user guide](user_guide.md).
