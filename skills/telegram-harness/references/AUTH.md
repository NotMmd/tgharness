# Authentication

## Unattended setup

Only on an explicit owner request for full access to one named account, with independent local operator access, run `tgharness account permissions NAME --full`. Match the returned ID and kind. If the owner provided a verified numeric ID, add `--expected-id ID`. A new local alias also needs `--create` and the ID; for bots add `--kind bot` and optionally `--protocol botapi`. Never guess an alias or ID. A signed-out account needs the owner’s private helper. Stop on failure, never request codes in chat.

This enables immediate writes and helper login. `data.mcpServers` is optional host configuration for **all chats** on this alias. Apply only if authorized. Never substitute it for narrower permissions. Inspect with `tgharness account permissions NAME`. Use `--off` to revoke both grants on request. Removing read access is separate.

## Delegated login

When the owner has authorized login for a pinned account, call `tg_login` with only `account`, or use `tgharness --agent account login NAME` on an authorized CLI. The local helper handles Telegram challenges. Verify the returned numeric ID, kind and protocol. Stop on mismatch, missing helper or denial. Do not install a helper, edit grants, collect secrets or switch accounts. Login is independent of write permission.

## Choose and check one account

1. `tgharness --agent doctor` checks local metadata only. Follow `guidance.actor` and `guidance.reason` alongside `next_action`. If several aliases exist, ask which one to use unless the user already specified it. A default, username, session file or socket does not identify the sender.
2. `tgharness --agent account status work` inspects just that alias. With permission, `tgharness --agent account status work --check` checks Telegram through the session owner. Compare `identity.id` (a decimal string) with the intended account. Only this check can return `auth: verified` here; `actor: none` means no further login step, not permission to write. Do not cache identity across calls or switch aliases after a failure.
3. Use `--account work` for subsequent reads. If a chat denies access, check its grant and permissions; a verified login alone does not grant chat access. Do not auto-join.

- **User:** choose an alias or authorize that exact account privately. Missing, expired and revoked sessions can all return `AUTH_REQUIRED`; use the reason to distinguish them. Never request secrets in chat.
- **Operator:** review disabled accounts, file access, setup or daemon compatibility. Do not enable accounts, replace sessions, restart services or bypass the owner automatically. Coordinate with the owner before login. For multiple accounts use `tgharness setup --no-login` for shared settings, then `tgharness account login work` in a private terminal. Fix an invalid configured default explicitly.
- **Agent:** `verify_with_permission` is a possible read, not consent. Stop on missing or mismatched identity. Do not send login input through a pipe, JSON, MCP or an agent terminal.

Identity checks over IPC require a compatible daemon. `SESSION_CHANGED` means the caller and daemon disagree on the alias-to-session mapping. Stop and ask the operator to reconcile it. A matching path does not prove the file contents or Telegram identity.

## Private terminal only

On first setup run `tgharness setup`. Choose **User** for your personal account or **Bot** for a bot. Only **Bot** prompts for a protocol. Confirm the [account type and protocol](ACCOUNTS.md#choose-a-sender) before login. For MTProto use your own API ID and hash from [Telegram](https://my.telegram.org/apps). The HTTP Bot API uses a bot token only. Never put credentials, bot tokens or pairing links in arguments, agent tools or chat.

### Personal account by QR

Install `qrencode` and choose **one** command in a private, unrecorded UTF-8 terminal. Replace `work` with the exact alias.

```bash
# First personal account
tgharness setup --qr
# Already registered but signed out
tgharness account login work --qr
# New alias with shared app credentials configured
tgharness account add work --login --qr
```

On the phone, switch to the intended account, open **Settings → Devices → Link Desktop Device** and scan the code. Enter the two-step password locally if prompted. Check the numeric ID before use. Never screenshot or forward the code. QR replaces the phone code, not the app credentials. It cannot be used for bots or combined with `--phone` or `--no-login`.

### Personal account by phone

The phone flow uses PyroTGFork:

1. `Client.connect()` determines whether the selected session is already authorized.
2. `Client.send_code(phone_number)` requests a confirmation code and returns a `phone_code_hash`.
3. `Client.sign_in(phone_number, phone_code_hash, phone_code)` authorizes the account.
4. If `SessionPasswordNeeded` is raised, the user enters their password privately for `Client.check_password(password)`. No hint is printed.

Choose `phone` at the sign-in prompt. For a registered alias, run `tgharness account login work` in your own terminal.

The terminal wizard uses hidden input for API hash, confirmation code, and 2FA password. Do not move those values through agent conversation history, shell arguments, logs, or JSON output.

Configuration defaults to:

```text
~/.config/tgharness/config.yaml
```

Session/data defaults to:

```text
~/.local/share/tgharness/
```

The config file is written with user-only permissions (`0600`). Treat `.session` and `.bot-token` files as credentials. A Bot API alias has no MTProto session; `session_exists: false` alone is not a login failure.

`account disable` does not revoke Telegram authorization. It only prevents tgharness from using the account and, when the daemon owns that Client, stops the live Client. `account remove --delete-session` is the explicit local session-deletion operation.

## Account choice

For autonomous or experimental agent behavior, prefer a dedicated Telegram account on a separate number controlled by the user. A stable virtual number may be used when the user retains reliable long-term control. Avoid disposable/recycled numbers because they can be reassigned or become inaccessible.

A separate account reduces impact on a primary account but does not bypass Telegram rules, FloodWaits, anti-spam controls, or account restrictions.

## PyroTGFork source of truth

Use only:

https://telegramplayground.github.io/pyrogram/index.html

The dependency is named `pyrotgfork`, while imports use the `pyrogram` namespace. Do not use upstream Pyrogram docs as the API contract for this project.
