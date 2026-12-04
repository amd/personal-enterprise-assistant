# Connect the AMD LLM Gateway

[Documentation](README.md) / LLM Gateway

**The gateway key lets Chief of Staff use AMD-hosted and cloud models.** It is a
subscription key from AMD's LLM gateway, not your AMD password, a Microsoft
sign-in code, or a Teams token. Connecting Microsoft does not supply this key.

![The LLM gateway onboarding screen in dark mode, with the key-management link and one AMD gateway key field](images/onboarding-gateway-dark.png)

## 1. Get your subscription key

1. Connect to the AMD network or VPN.
2. Open [AMD LLM Gateway key management](https://llm.amd.com/key-management)
   and sign in with your AMD account if prompted.
3. Request a **new personal key for Chief of Staff**. Give it its own key
   rather than reusing one that another tool (Claude Code, a script, another
   app) already uses, so you can replace or revoke it without breaking
   anything else. If your account cannot request one, ask the gateway
   administrators for access.

The two built-in AMD gateway providers share one subscription key. Teams uses
your Microsoft sign-in. Local inference uses the model installed on your PC.

**Keep it private.** Copy only the key value shown on the key-management page.
Never paste it into chat, screenshots, an issue, or a command-line argument.

## 2. Paste it once

On first launch, **LLM gateway** is the first onboarding step, before
**Microsoft**. To return later, open **Settings → Onboarding → LLM gateway**;
choose **Manage keys** if the connected summary is showing.

1. Under **Paste a key**, paste into **AMD gateway key**. Leave **Set an
   environment variable instead** closed; pasting is the supported path.
2. Choose **Connect** and wait for **Checking…** to finish.
3. Check both provider lines:

   | Provider | What it serves |
   |---|---|
   | `amdoai` | The gateway's OpenAI-compatible cloud surface |
   | `amdonprem` | AMD's on-prem model surface |

Both normally say **using this key**. They share one stored credential named
`amd-gateway`; two provider rows do **not** mean two keys.

![LLM gateway onboarding after saving a fictional key, showing only its length and fingerprint and both providers using this key](images/onboarding-gateway-saved-dark.png)

A saved key is shown only by its character count and SHA-256 fingerprint.
To replace it, choose **Remove**, then paste the replacement. Removal affects
both providers using that stored key; it does not revoke the key in the portal.

## 3. Check that a model actually works

**Stored is not the same as tested.** The status can confirm a key is present
without proving the gateway accepts it or a model can answer.

- If you use [Demo mode](demo_mode.md), check that the **chat** job is assigned
  to an `amdoai` cloud model before testing. A local-model reply does not test
  the gateway.
- Send a short chat such as **“Reply with ready.”** Check that a reply arrives
  without a model or authentication error.
- Then continue [Microsoft and Teams setup](teams_setup.md). That is a
  separate sign-in, not another gateway key.

## If something does not work

| What you see | What to do |
|---|---|
| Microsoft is connected, but cloud chat fails | Configure **LLM gateway** separately. A Microsoft device code belongs in Microsoft's sign-in page, not the gateway field. |
| Key rejected or no models discovered | Recopy the key value from key management and check network/VPN access. If it still fails, request a new personal key for Chief of Staff. |
| You were issued an **application key** | This setup needs a **personal** key. Request one on the key-management page instead. |
| **Stored**, but Lemonade could not be reached or the check could not be made | The key may be saved but not yet checked. Close and reopen the app so its background service restarts, then retry. Don't request a new key just because the local model server is unavailable. |
| A provider says it uses an environment variable | Someone has set a `LEMONADE_*_API_KEY` variable on this machine, and it takes priority over the key pasted here. Ask whoever manages the machine; you do not need to set one yourself. |
| Cloud models disappear after a restart | Reopen **Manage keys** and confirm the key is still stored. Chief of Staff sends its stored key to the model server again each time its service starts. |

For the gateway itself, see the
[official AMD LLM Gateway documentation](https://llm.amd.com/api-details#api=amd-llm-webapi-prod).
Command-line checks are in the [command-line guide](developer/command_line.md#models-and-lemonade).

Next: [Connect Microsoft and Teams](teams_setup.md) · [All guides](README.md#get-started)

*Screenshots: actual frontend with fictional data, dark mode, full 1280 × 1024
app frame. They illustrate onboarding states, not a live gateway validation.*
