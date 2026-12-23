# Getting started

Open Personal Enterprise Assistant and follow the connection wizard. You can revisit any connection in **Settings → Onboarding**.

The standard connection list starts with Outlook.com, followed by Gmail, GitHub, Jira Cloud and Hacker News. Skip Outlook.com for now because personal sign-in is unavailable. Your organization can add Microsoft work or school accounts, gateways or Jira services and change the order.

1. On a connection you want to use, choose **Add account**. For Microsoft, follow the device sign-in instructions in your browser, then return to the app. For Gmail, enter your personal address and app password. A gateway or Jira screen shows the endpoint and instructions supplied by your organization.
2. Complete verification and check that the account reads **Connected**. Use **Add another account** for a second identity or **Reconnect** to reauthenticate the selected account. You can skip unused connections and return to them in Settings.
3. Select **Start first sync** and watch the activity indicator while the app collects items and extracts tasks.

When tasks appear, select one to see its summary and sources. To bring in work from a repository, topic, or local folder, first select it in **Settings**, then run **Sync**.

## Run chat and briefings with local Lemonade

1. Finish onboarding with **Done**. You can skip Microsoft and the other online sources while trying the app with local data.
2. Open **Settings → Appearance** and enable **Demo**. In **Worker Endpoints → Jobs**, use each job’s model picker. Select a chat model listed under **This laptop** for all seven jobs. **Private** also uses other endpoints, so selecting that preset leaves some jobs elsewhere.
3. Choose a local model that supports tool calling for **Chat**. One tested configuration uses **Qwen3-8B-GGUF** for all seven jobs with the model downloaded in Lemonade. Wait for model preparation to finish before sending a message. If a model cannot load on your device, choose a smaller compatible local model and retry.
4. Turn **Demo** off to return to the workspace. Choose a folder containing a sample document in **Settings → Files**, then run **Sync**. Once a task is visible, ask chat for its title and compare the reply with the task list. Turn **Demo** back on to inspect model activity after chat and the next briefing.

Public web search requires a configured, supported gateway with web search access. Without one, chat displays **Web search unavailable** for a failed search. Local task lookup and briefing generation use the local models you selected.
