# Multi-account sessions

Operator reference. Agents should use [account guidance](AUTH.md) instead of changing the registry. Use a separate account on a durable number you control for autonomous work; disposable numbers risk loss of access. Premium status or a separate account does not prevent Telegram restrictions.

## Choose a sender

Select the sender **before** choosing a transport. For an agent, use `tg_accounts` or local `account status NAME` to check the configured kind, protocol and expected ID. With permission check the live identity. A matching ID proves which account responded, not that it was the one the user intended. Ask when the sender is unclear.

| Sender | Login | Use it for |
|---|---|---|
| User · MTProto | Telegram app credentials and [phone or QR](AUTH.md#personal-account-by-qr) | Personal chats, history and authorized Mini Apps |
| Bot · MTProto (recommended for bots) | App credentials and a bot token | Events and broader client features, subject to Telegram bot limits |
| Bot · HTTP Bot API | Bot token only | Identity, numeric chat checks and reviewed plain-text sends. No history, events, media, replies or topics |

MTProto aliases use distinct PyroTGFork sessions. The HTTP route has no MTProto session. Both bot routes require `--expected-id` and support only text in the reviewed send flow. For an existing MTProto setup, register one or both routes from a private terminal, replacing the sample bot ID:

```bash
tgharness account add support --kind bot --protocol mtproto --expected-id 123456789 --login
tgharness account add support-http --kind bot --protocol botapi --expected-id 123456789 --login
```

Grant each alias separately. An agent may use both for independent operations on the same verified bot. Never switch aliases after a denial, failure or uncertain send. Check the receipt on the original route. Review sender, protocol and destination before approving.

For a proxy, append `--proxy-endpoint http://127.0.0.1:8080` to `account add`. Use a host and port without credentials. Both routes support HTTP CONNECT; only MTProto also supports SOCKS4/5. This is not a custom Bot API URL.

## Register and authorize

```bash
tgharness account add work --login
```

Or separate registration from authorization:

```bash
tgharness account add work --disabled
tgharness account login work
tgharness account enable work
```

`account login` is interactive and must be run by the user locally when Telegram asks for secrets.

## Inspect state

```bash
tgharness account list
```

The result exposes non-secret registry/runtime fields such as account name, underlying session name, whether it is enabled, whether its session file exists, whether it is the default, and whether the long-running server currently owns it.

## Target commands

Default account:

```bash
tgharness me
```

One named account:

```bash
tgharness --account work me
```

Selected accounts:

```bash
tgharness --agent --accounts default,work me
```

All enabled accounts:

```bash
tgharness --all-accounts me
```

Do not expand a single-account task to multiple accounts unless the user's intent requires it.

## Enable and disable

```bash
tgharness account disable work
tgharness account enable work
```

Disabled accounts cannot be selected for Telegram operations. With `tgharness serve` running, disabling stops its live Client and enabling starts the authorized Client. Disabling does not log out of Telegram or delete the session.

## Default account

```bash
tgharness account default work
```

A disabled account cannot be made the default.

## MTProto identity and profile inspection

```bash
tgharness account info work
```

This returns:

- non-secret harness account/session metadata
- the full JSON-serialized `User` from PyroTGFork `get_me()`
- a fuller chat/profile object when `get_chat("me")` succeeds
- `profile_photo_count` from `get_chat_photos_count("me")`

Request photo metadata only when needed:

```bash
tgharness account info work --photos 5
```

Inspect multiple enabled identities in one call:

```bash
tgharness --accounts default,work account info
tgharness --all-accounts account info
```

Download profile photos for local vision inspection:

```bash
tgharness account photos work --limit 5 --download
tgharness --accounts default,work account photos --limit 2 --download
```

The JSON returns local file paths. Only inspect a returned path with permission, after checking the account and file. File IDs may not be portable across accounts. Photos are not downloaded by default. Each MTProto account must map to a distinct session file; duplicate mappings are rejected.

## Remove an account

Registry only:

```bash
tgharness account remove work
```

Registry plus local credentials (MTProto session files or the HTTP route’s `.bot-token` file):

```bash
tgharness account remove work --delete-session
```

The latter is destructive to local authorization state. It neither deletes the Telegram account nor revokes a bot token.

## Multi-account JSON

A multi-account operation returns one child result per account under `data.results`. Each child keeps its own `ok`, `data`, `error`, and `meta.account`. The parent `meta` contains success/failure counts. Treat any nonzero `failure_count` as a partial failure that must be surfaced.
