# Set up Telegram

This integration creates a Telegram channel account: a bot the person talks
to, answered by one of their agents. It works on any instance, because the
bot fetches its messages from Telegram (no public address needed).

1. The person opens `@BotFather` in Telegram, sends `/newbot`, picks a name
   and a username ending in `bot`, and gets a token.
2. Save the token as a credential: ask with `request_credential` (kind
   `token`, for example ID `telegram-bot`), never in chat.
3. Configure `cognis.telegram` with `agent_id` (the agent that answers),
   `bot_token` (the credential ID) and optionally `display_name`.
4. `package_check` confirms the bot is connected. The person then writes to
   the bot; because the account uses pairing, the first message asks them to
   approve the sender in Cognis (Channels). Only approved senders reach the
   agent.

`integration_check_failed` usually means a wrong or revoked token: create a
new one with `/token` in BotFather and update the credential.
