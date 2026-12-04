# Connect Microsoft Teams

[Documentation](README.md) / Teams setup

**Connect Microsoft once for Mail, Calendar and Teams.** There is no separate
Teams sign-in, API key, or Teams code to obtain. You need your AMD work account
and access to Microsoft's sign-in service.

## 1. Get the code in Chief of Staff

Open **Settings > Onboarding**. Choose **Next** from **LLM gateway** to reach
**Microsoft** (screen 2 of 5). If it already says **Connected**, check the
account and the Teams status below it; you may already be done.

![Microsoft onboarding in dark mode, with numbered instructions to copy a one-time code, open the sign-in page and wait for confirmation](images/onboarding-microsoft-dark.png)

On the Microsoft screen:

1. Under **Copy this one-time code**, choose **Copy**.
2. Choose **Open the sign-in page**.
3. Keep Chief of Staff open while you finish in the browser.

**Where does the code come from?** Chief of Staff requests a device-code
sign-in from Microsoft. Microsoft issues the code; the app displays it. The
browser does not generate a code for you to paste back into the app.

If the button cannot open your browser, Microsoft's
[device sign-in page](https://microsoft.com/devicelogin) is the manual entry
point. Opening that page alone does **not** give you a code: start in Chief of
Staff first. The app's button uses the verification URL returned by Microsoft
for your sign-in.

## 2. Enter it on Microsoft's page

Enter the code **from Chief of Staff into the Microsoft page**, then follow
Microsoft's prompts to sign in with your AMD work account and complete any
required MFA or approval. Check the account and application shown before
continuing; cancel if this is not a sign-in you started.

- Enter your password and MFA response only in your organization's trusted
  Microsoft sign-in flow, never in Chief of Staff or a support chat.
- Do not look for a Teams developer portal, create an app registration, or
  copy tokens from browser developer tools.
- Return to Chief of Staff when the browser says you have completed sign-in.
  There is no browser-issued code or token to paste into the app afterward.

## 3. Check Teams, then sync

Wait for the app to say **Signed in as…**. When you revisit the Microsoft
screen, it shows **Connected — signed in as…** and a **Sign in again** button.
Check the **Mail**, **Calendar** and **Teams** rows beneath it.

![Microsoft onboarding after connection, showing the signed-in account and separate Mail, Calendar and Teams status rows](images/onboarding-teams-dark.png)

**Teams is a status row on Microsoft, not another onboarding screen.**
The app obtains its Teams session in the background using the Microsoft
refresh token. You do not provide a second credential.

An OK Teams row means a Teams session is available; it is not proof that all
messages have been fetched. A cached session can pass this check without a
fresh message request.

Finish onboarding and choose **Start first sync** when you are ready; on an
existing setup, run **Sync**. Signing in or closing onboarding does not start
a sync by itself. Check the sync activity for Teams results or a source failure.

## Reconnect or recover

| What you see | What to do |
|---|---|
| Microsoft is already connected | No new code is needed. To renew the session, choose **Sign in again** and complete the same browser flow. |
| “Your Microsoft session has ended” or `expired` | Reconnect on **Settings > Onboarding > Microsoft**. If an automatically opened screen still shows **Signed in**, use **Sign in with a different account** to begin the browser flow again. |
| No code, or sign-in fails before opening the browser | Check network access to Microsoft, then leave and reopen the Microsoft screen. |
| Browser rejects an expired code | Return to Microsoft onboarding and restart the flow. Use the code currently displayed; reopening before expiry may intentionally show the same still-valid code. |
| Browser completes, app still waits | Leave the app open for its next check. Avoid running several sign-in attempts at once. If it stays stuck, leave and reopen the Microsoft screen. |
| `AADSTS65002` | This is an app-registration/pre-authorization problem. Do not add Graph scopes or create another registration; report the error to the app maintainer or your organization's identity support without including credentials. |
| Mail and Calendar work, but Teams is `unavailable` | Teams uses an unsupported API. This is not a request for another code; repeated sign-ins are not the remedy. Other sources can continue without Teams. |
| Status is slow or briefly looks unchanged | Checks contact several services and may take time; status is cached briefly. Let the check finish, then revisit the screen rather than repeatedly restarting sign-in. |

Prefer a terminal? Microsoft sign-in and a test Teams fetch are in the
[command-line guide](developer/command_line.md#sign-in).

## Limits and credential safety

- **Teams access is best-effort.** Microsoft doesn't offer an approved way for
  apps like this one to read Teams chats at AMD, so the app uses the same
  connection the Teams web client uses. Microsoft can change it without
  notice. A successful Microsoft sign-in does not guarantee Teams availability.
- **This is recent chat activity, not a complete Teams archive.** The connector
  examines at most 50 conversations and reads text/rich-text history for
  active chats: up to three pages of 50 messages per chat, with a shared cap
  of 30 history requests per sync. A failed or capped history read can leave
  only that chat's latest message. Do not treat missing content as proof that
  nobody replied.
- **Do not share live codes or tokens.** Only enter a code from a sign-in you
  started. Redact codes, account details and private message content from
  screenshots or bug reports. Never send passwords, MFA codes, Graph refresh
  tokens or Skype tokens to a person or chatbot.
- **Tokens are app-managed.** The Windows app uses Credential Manager for
  small secrets and DPAPI-encrypted files for larger ones. Do not export,
  edit or copy the vault to another machine. Signing out is not data erasure:
  fetched messages already stored locally remain.

[Gateway setup](LLM_gateway_setup.md) · [All guides](README.md#get-started)

*Screenshots: actual frontend with fictional data, dark mode, full 1280 × 1024
app frame. `DEMO-CODE` and `you@example.com` are examples, not usable sign-in
details. The connected state illustrates the UI, not a live Microsoft sign-in
or Teams fetch.*
