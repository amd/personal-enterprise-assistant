# Connection wizard behavior

The wizard shows a connected summary only after the service verifies the credential.
At least one relevant status row must exist, and all relevant rows must be OK with no
remedy. A stored token, an empty response, or a pending request cannot establish that
the account works. A screen without credentials keeps its own setup instructions.

A connected user can reopen the form to reconnect. Keep connector status visible so a
user can see which integration needs attention.

## Microsoft

Mail and calendar share a Microsoft credential. Teams has a separate availability
check. A Teams failure alone should not ask the user to sign in to Microsoft again.

Opening the Microsoft screen automatically must never mint a device code. If the
previous code expired, show its status and let the user start sign-in with the button.
See the [Microsoft and Teams guide](teams_setup.md) for the user flow.
