# Getting started

Open Chief of Staff and follow the connection wizard. You can revisit any connection in **Settings → Onboarding**.

1. On **LLM gateway**, enter your AMD gateway key to enable the models that use it. To run models locally, choose **Skip** and follow the local setup below before starting your first sync.
2. On **Microsoft**, follow the device sign-in instructions in your browser and return to the app to check the connection. Mail and calendar share this sign-in. Check Teams separately on the same screen. If only Teams is unavailable, check its status before reconnecting Microsoft. If a device code expires, start sign-in again for a fresh code.
3. Continue through **GitHub**, **Jira**, and **Hacker News**. You can skip a source and return to it later.
4. Select **Start first sync**. This starts with the last eight hours of work. Watch the activity indicator while the app collects items and extracts tasks.

![Microsoft connection screen showing device sign-in steps](../images/onboarding-microsoft-dark.png)

When tasks appear, select one to see its summary and sources. To bring in work from a repository, topic, or local folder, first select it in **Settings**, then run **Sync**.

## Run chat and briefings with local Lemonade

1. Finish onboarding with **Done**. You can skip Microsoft and the other online sources while trying the app with local data.
2. Open **Settings → Appearance** and enable **Demo**. In **Worker Endpoints → Jobs**, use each job’s model picker. Select a chat model listed under **This laptop** for all eight jobs. **Private** also uses other endpoints, so selecting that preset leaves some jobs elsewhere.
3. Choose a local model that supports tool calling for **Chat**. One tested configuration uses **Qwen3-8B-GGUF** for all eight jobs with the model downloaded in Lemonade. Wait for model preparation to finish before sending a message. If a model cannot load on your device, choose a smaller compatible local model and retry.
4. Turn **Demo** off to return to the workspace. Choose a folder containing a sample document in **Settings → Files**, then run **Sync**. Once a task is visible, ask chat for its title and compare the reply with the task list. Turn **Demo** back on to inspect model activity after chat and the next briefing.

Public web search requires an AMD Gateway key. Without one, chat displays **Web search unavailable** for a failed search. Local task lookup and briefing generation use the local models you selected.
