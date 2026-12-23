# Connect a model gateway

Open **Settings → Onboarding** and select the gateway your deployment provides. The screen shows the service endpoint and your organization’s instructions for requesting a key. A standard installation has no gateway configured. See [Deployment profiles](deployment_profiles.md) for administrator setup.

1. Request a key for your own account through your organization’s approved process. Keep the value out of chat, issue reports and screenshots.
2. Choose **Add account**, enter the key and select **Verify and connect**. Personal Enterprise Assistant checks the configured service before saving the credential in your local protected store.
3. Check that the account reads **Connected**. For another key on the same service, choose **Add another account**. Each verified account has its own Lemonade model provider.
4. In the model settings, select a model from that provider for a job and run the job. A successful catalog check establishes access to the service. Running a job confirms the selected model can handle that request.

## If something does not work

Check the displayed endpoint and any network access your organization requires. If the key expires, choose **Reconnect** for that account and verify the replacement. **Disconnect** removes its saved credential from Personal Enterprise Assistant. Revoke a key at the issuing service if needed.

If your deployment has no model gateway, configure local models instead. See [Getting started](manual/start.md#run-chat-and-briefings-with-local-lemonade).
