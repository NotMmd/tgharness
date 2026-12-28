# Authentication

## Choose and check one account

1. `tgharness --agent doctor` checks local metadata only. Follow `guidance.actor` and `guidance.reason` alongside `next_action`. If several aliases exist, ask which one to use unless the user already specified it. A default, username, session file or socket does not identify the sender.
2. `tgharness --agent account status work` inspects just that alias. With permission, `tgharness --agent account status work --check` checks Telegram through the session owner. Compare `identity.id` (a decimal string) with the intended account. Only this check can return `auth: verified` here; `actor: none` means no further login step, not permission to write. Do not cache identity across calls or switch aliases after a failure.
3. Use `--account work` for subsequent reads. If a chat denies access, check its grant and permissions; a verified login alone does not grant chat access. Do not auto-join.

- **User:** choose an alias or authorize that exact account privately. Missing, expired and revoked sessions can all return `AUTH_REQUIRED`; use the reason to distinguish them. Never request secrets in chat.
- **Operator:** review disabled accounts, file access, setup or daemon compatibility. Do not enable accounts, replace sessions, restart services or bypass the owner automatically. Coordinate with the owner before login. For multiple accounts use `tgharness setup --no-login` for shared settings, then `tgharness account login work` in a private terminal. Fix an invalid configured default explicitly.
- **Agent:** `verify_with_permission` is a possible read, not consent. Stop on missing or mismatched identity. Do not send login input through a pipe, JSON, MCP or an agent terminal.

Identity checks over IPC require a compatible daemon. `SESSION_CHANGED` means the caller and daemon disagree on the alias-to-session mapping. Stop and ask the operator to reconcile it. A matching path does not prove the file contents or Telegram identity.

## Private terminal only

The harness user-login flow follows PyroTGFork's authorization primitives:

1. `Client.connect()` determines whether the selected session is already authorized.
2. `Client.send_code(phone_number)` requests a confirmation code and returns a `phone_code_hash`.
3. `Client.sign_in(phone_number, phone_code_hash, phone_code)` authorizes the account.
4. If `SessionPasswordNeeded` is raised, the user enters their password privately for `Client.check_password(password)`. No hint is printed.

Use:

```bash
tgharness setup
```

for shared API configuration plus the first/default account, or:

```bash
tgharness account add work --login
tgharness account login work
```

for additional account sessions.

The terminal wizard uses hidden input for API hash, confirmation code, and 2FA password. Do not move those values through agent conversation history, shell arguments, logs, or JSON output.

Configuration defaults to:

```text
~/.config/tgharness/config.yaml
```

Session/data defaults to:

```text
~/.local/share/tgharness/
```

The config file is written with user-only permissions (`0600`). Treat every `.session` file as an authentication credential.

`account disable` does not revoke Telegram authorization. It only prevents tgharness from using the account and, when the daemon owns that Client, stops the live Client. `account remove --delete-session` is the explicit local session-deletion operation.

## Account choice

For autonomous or experimental agent behavior, prefer a dedicated Telegram account on a separate number controlled by the user. A stable virtual number may be used when the user retains reliable long-term control. Avoid disposable/recycled numbers because they can be reassigned or become inaccessible.

A separate account reduces impact on a primary account but does not bypass Telegram rules, FloodWaits, anti-spam controls, or account restrictions.

## PyroTGFork source of truth

Use only:

https://telegramplayground.github.io/pyrogram/index.html

The dependency is named `pyrotgfork`, while imports use the `pyrogram` namespace. Do not use upstream Pyrogram docs as the API contract for this project.
