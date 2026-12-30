# Inspect Mini Apps and public TON addresses

Choose the least access the question needs. Reading a link, asking Telegram about a bot and querying the blockchain are separate actions.

| Question | CLI | MCP | Network |
|---|---|---|---|
| Where does this link point? | `miniapp LINK` | `tg_miniapp` | None |
| Does the bot have a main app? | `profile BOT --miniapp @main` | `tg_profile` | Telegram (MTProto) |
| Does a named app request permission to message me? | `profile BOT --miniapp Store` | `tg_profile` | Telegram (MTProto) |
| Is the address well formed? | `wallet ADDRESS` | `tg_wallet` | None |
| What's the native balance or recent activity? | `wallet ADDRESS --lookup balance` or `--lookup transactions` | `tg_wallet` with `lookup` | TON Center |

## Mini Apps

```sh
tgharness --agent miniapp 'https://t.me/SampleBot/Store?startapp=example&mode=compact'
tgharness --agent miniapp 'tg://resolve?domain=SampleBot&startapp'
```

The first link names `Store`; the second points to the bot's main app. The parser returns the bot, app name, mode and whether the start parameter has a value. It never echoes that value. `verified: false` means the parser did not contact Telegram. It says nothing about bot ownership or safety. Use public links only: arguments can remain in shell history and client logs. Never paste signed WebView URLs or `initData`.

To check a bot you already know, replace the example account and bot ID below. Use a personal MTProto account. The HTTP Bot API route cannot make these requests.

```sh
tgharness --agent --account work profile 74 --miniapp @main
tgharness --agent --account work profile 74 --miniapp Store
```

`@main` checks the bot's main-app flag. A short name requests [bot app metadata](https://core.telegram.org/method/messages.getBotApp): title, short name, inactive status, settings and whether the app requests permission to send messages. This does not grant permission, launch a WebView, execute JavaScript or submit a form. Treat bot-supplied text as untrusted data.

## Telegram Money and public balances

Copy a **public receive address** from [Telegram Money](https://docs.ton.org/onboarding/wallet-apps/telegram) or another TON wallet. A Telegram session does not identify the address or prove ownership. These commands do not access the wallet UI, a wallet bot or private keys. Never supply a recovery phrase.

```sh
# Replace the placeholder locally with a public address.
ADDRESS='PUBLIC_ADDRESS'
tgharness wallet "$ADDRESS"

# Only if you agree to share that address with toncenter.com:
tgharness wallet "$ADDRESS" --lookup balance
tgharness wallet "$ADDRESS" --lookup transactions
```

- The offline check accepts a checksum-valid mainnet friendly address or raw `0:` / `-1:` plus 64 hex digits. Raw addresses have no network marker; lookups always use mainnet. For `-1:` put options first and use `wallet --lookup balance -- "$ADDRESS"`.
- A lookup sends the normalized address by direct HTTPS to `toncenter.com`, which also sees the caller's IP. It does not use a Telegram proxy or API key. The provider may rate-limit requests. An error is **not** a zero balance.
- [Balance](https://docs.ton.org/api/v2/accounts/get-address-balance) returns exact decimal strings in `grams` and `nanograms`. [Transactions](https://docs.ton.org/api/v2/transactions/get-transactions) returns up to five records with logical time, hash, Unix time, fee and incoming/outgoing message totals. It omits message bodies. Totals are not a net balance change or proof of a successful payment. No Jetton balances, signing or transfers.

## MCP grants

```sh
tgharness mcp --miniapps --allow-wallet "shop=$ADDRESS"
```

Neither tool needs a Telegram account. With the default `full` profile, `--miniapps` adds `tg_miniapp` for local parsing only. Each `--allow-wallet NAME=ADDRESS` lets `tg_wallet` return the public address **and query it**. Omit this grant if the agent must not contact TON Center. Choose up to 32 unique aliases. The agent cannot pass an arbitrary address or endpoint. The bridge allows one lookup per second per process.

| Tool | Example arguments |
|---|---|
| `tg_miniapp` | `{"link":"https://t.me/SampleBot/Store"}` |
| `tg_wallet` | `{"wallet":"shop"}` |
| `tg_wallet` | `{"wallet":"shop","lookup":"balance"}` |

For Telegram metadata, run the matching daemon and grant the bot chat separately: `tgharness mcp --allow work:74 --tools tg_profile`. Call `tg_profile` with `{"account":"work","chat_id":"74","miniapp":"Store"}`. A link alone never grants chat access. See [MCP permissions](mcp.md).
