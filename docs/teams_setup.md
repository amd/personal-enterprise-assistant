# Connect Microsoft Teams

[Documentation](README.md) / Teams setup

**Connect Microsoft once for Mail, Calendar and Teams.** There is no separate
Teams sign-in, API key, or Teams code to obtain. You need your authorized work or school account
and access to Microsoft's sign-in service.

## 1. Get the code in Personal Enterprise Assistant

Open **Settings → Onboarding** and navigate to the Microsoft connection. Select
**Work or school account**, then choose **Add account**. To renew an existing
session, choose **Reconnect** beside the account.

On the Microsoft screen:

1. Under **Copy this one-time code**, choose **Copy**.
2. Choose **Open the sign-in page**.
3. Keep Personal Enterprise Assistant open while you finish in the browser.

**Where does the code come from?** Personal Enterprise Assistant requests a device-code
sign-in from Microsoft. Microsoft issues the code; the app displays it. The
browser does not generate a code for you to paste back into the app.

If the button cannot open your browser, Microsoft's
[device sign-in page](https://microsoft.com/devicelogin) is the manual entry
point. Opening that page alone does **not** give you a code: start in
Personal Enterprise Assistant first. The app's button uses the verification URL returned by Microsoft
for your sign-in.

## 2. Enter it on Microsoft's page

Enter the code **from Personal Enterprise Assistant into the Microsoft page**, then follow
Microsoft's prompts to sign in with your authorized work or school account and complete any
required MFA or approval. Check the account and application shown before
continuing; cancel if this is not a sign-in you started.

- Enter your password and MFA response only in your organization's trusted
  Microsoft sign-in flow, never in Personal Enterprise Assistant or a support chat.
- Do not look for a Teams developer portal, create an app registration, or
  copy tokens from browser developer tools.
- Return to Personal Enterprise Assistant when the browser says you have completed sign-in.
  There is no browser-issued code or token to paste into the app afterward.

## 3. Check the connection

Return to Personal Enterprise Assistant and wait for the account to show **Connected**. Teams uses
the same Microsoft sign-in. Choose **Start first sync** on a new installation or
**Sync** beside the account. Check the resulting activity for Teams messages or a
reported source failure.

## Reconnect or recover

| What you see | What to do |
|---|---|
| Microsoft is already connected | No new code is needed. To renew the session, choose **Reconnect** and complete the same browser flow. |
| “Your Microsoft session has ended” or `expired` | Reconnect on **Settings > Onboarding > Microsoft**. Choose **Reconnect** next to the affected account. |
| No code, or sign-in fails before opening the browser | Check network access to Microsoft, then leave and reopen the Microsoft screen. |
| Browser rejects an expired code | Return to Microsoft onboarding and restart the flow. Use the code currently displayed; reopening before expiry may intentionally show the same still-valid code. |
| Browser completes, app still waits | Leave the app open for its next check. Avoid running several sign-in attempts at once. If it stays stuck, leave and reopen the Microsoft screen. |
| `AADSTS65002` | This is an app-registration/pre-authorization problem. Do not add Graph scopes or create another registration; report the error to the app maintainer or your organization's identity support without including credentials. |
| Mail and Calendar work, but Teams is `unavailable` | Teams uses an unsupported API. This is not a request for another code; repeated sign-ins are not the remedy. Other sources can continue without Teams. |
| Status is slow or briefly looks unchanged | Checks contact several services and may take time; status is cached briefly. Let the check finish, then revisit the screen rather than repeatedly restarting sign-in. |

Prefer a terminal? Microsoft sign-in and a test Teams fetch are in the
[command-line guide](developer/command_line.md#sign-in).

## Limits and credential safety

- **Teams access is best-effort.** The connector uses the Teams web client's session
  flow. Microsoft can change it and your tenant can restrict it. Check sync results
  separately for Teams, mail and calendar.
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
