# Improve automatic project matching

[Documentation](README.md) / [Projects](projects.md) / Instructions

**Instructions are the project's matching prompt.** They guide project assignment—not task ranking, summaries, chat style, or arbitrary automation.

## 1. Make the match specific

Open **Settings > Projects**, then the pencil beside **Orchid release**. Edit **Instructions** and choose **Save**.

![Editing Orchid release instructions in Settings, narrowing the match to readiness and checklist work](images/project-instructions-dark.png)

| Before | After |
|---|---|
| Mail, Teams messages, and Jira issues about Orchid, also called Bluefin or Blue-fin. | Orchid release readiness and checklist work, including Bluefin and Blue-fin. General planning belongs in Planning. |

Use the up arrow to place **Orchid release** above **Planning**. If the model says both fit, the higher project wins.

![Saved Orchid release instructions above the broader Planning project in precedence order](images/project-instructions-saved-dark.png)

## 2. Sync, then check

Close Settings, run **Sync** and wait for it to finish. Open a matching task and check **Project**.

![Example result: the Blue-fin readiness task is assigned to Orchid release and marked Chosen by the model](images/project-matching-result-dark.png)

**Example:** Blue-fin readiness work lands in **Orchid release**. Your [manually filed checklist task](task_projects.md) stays where you put it.

- Saving does not move tasks immediately. On the next sync, instruction changes make eligible, unlocked tasks due for matching again—even if their source evidence did not change.
- A **Set by you** task stays locked. Use **Let the model decide** if you want it reconsidered.
- Check the result; model matching is not a guaranteed keyword rule. If sync reports a failure, resolve it and retry.

## Copy a starting point

| Match by | Instructions |
|---|---|
| Product and aliases | Anything about Orchid or Bluefin, including Bluefin's old name Blue-fin. |
| People or team | Emails and Teams messages from Dana Lee or the Nimbus release team. |
| Issue keys and topics | Jira issues in the KESTREL project, and any mail about the Q4 launch. |

Keep each project's instructions distinct. For a wrong assignment, **move this task**, then **refine the instructions** for other unlocked tasks.

**Planned, not available:** “Move this task to Orchid release and suggest a matching rule.” A proposed workflow would support chat-assisted moves and instruction drafts. Saving those drafts would require your explicit confirmation; use the picker and Settings today.

*Screenshots: fictional data, dark mode, full 1280 × 1024 app frame. The matching result is an illustrative, controlled example; check your own sync results.*
