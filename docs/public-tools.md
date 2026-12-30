# Telegram Mini Apps and Telegram Money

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

## Run a reviewed Mini App

Install the `browser` extra where the daemon runs (`uv sync --locked --extra browser --extra mcp` from a checkout; keep any other extras you use). Install system `chromium` and use a **non-root** account with Chromium sandbox support. Restart the matching daemon. This is not the offline link parser.

Only run a **trusted** app. Confirm its numeric bot ID and HTTPS origin independently. A launch shares your Telegram identity with the app and executes its JavaScript even without steps. The app can change state, and its UI can change between preview and execution. Never provide credentials, wallet approvals, secrets or payment instructions as steps. The steps appear in shell history and local review data.

```sh
# Synthetic example: replace the bot ID, app name, origin and public UI labels.
steps='[{"fill":"Filter","value":"apple"},{"click":"Find"},{"expect":"Found apple"}]'
tgharness --agent --account work miniapp-run 74 Store https://shop.example.org --steps "$steps" --dry-run
# Review the sender ID, bot, origin, and every step in a private terminal.
tgharness approve PLAN_ID
tgharness --agent --account work miniapp-run 74 Store https://shop.example.org --steps "$steps" --execute PLAN_ID
```

Use `@main` instead of `Store` for a main app. A preview checks identity but does not request a WebView. Execution consumes the plan once before requesting a launch URL. TGHarness does not request bot write access. The worker receives the URL privately and returns only completion, not the DOM, signed URL, cookies or screenshots. An `expect` step waits for an exact visible string. A `click` targets one exact button name. `fill` targets one labeled text/search field or textarea. Use at most five steps; finish with `expect` to check a visible result. Completion is not proof of a server-side action. For any uncertain outcome, check `receipt PLAN_ID` and the app itself. Do not replay.

This runner is for single-origin HTTPS apps with public IPv4, not a full Telegram client. Browser requests go directly from the host, not through the Telegram proxy. The worker limits requests and response sizes, blocks redirects, external resources and WebSockets, and closes after one run. Apps requiring a CDN, a native Telegram bridge, a menu launch, `startapp` payloads or a persistent session may not work. Do not disable the sandbox to fix an unsupported app.

For MCP, each launch requires **both** chat and app grants. `--miniapps` alone cannot launch anything:

```sh
tgharness mcp --allow work:74 --allow-app work:74:Store=https://shop.example.org \
  --writes reviewed --tools tg_miniapp_run,tg_receipt
```

With `--writes reviewed`, call `tg_miniapp_run` with `{"account":"work","chat_id":"74","app":"Store","origin":"https://shop.example.org","steps":"[{\"expect\":\"Products\"}]"}`. After the operator approves, repeat the same arguments on that connection with `execute` set to the plan ID. `--writes preview` allows planning only. With [automatic writes](mcp.md#delegate-actions), this same call launches the app immediately unless you include `"dry_run":true`.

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
- [Balance](https://docs.ton.org/api/v2/accounts/get-address-balance) returns exact decimal strings in `grams` and `nanograms`. [Transactions](https://docs.ton.org/api/v2/transactions/get-transactions) returns up to five records with logical time, hash, Unix time, fee and incoming/outgoing message totals. It omits message bodies. Totals are not a net balance change or proof of a successful payment. The public lookup does not include Jettons or signing.

## Connect Telegram Money and request a Gram transfer

The CLI and MCP can draft **one unsigned mainnet message** locally. Supply a different recipient in checksum-valid friendly form and a positive decimal amount with at most nine places. No memos, tokens, contracts with custom payloads or multi-recipient transfers. Verify the complete address outside the agent; a checksum does not verify the recipient.

```sh
tgharness wallet "$ADDRESS" --to "$RECIPIENT" --grams 0.25
```

MCP: `tg_wallet` accepts `{"wallet":"shop","to":"RECIPIENT_FRIENDLY_ADDRESS","grams":"0.25"}`. `submitted: false` means nothing was sent. The draft does not authorize a transfer. No MCP or agent tool can initiate wallet pairing, signing or broadcast.

**Private terminal only:** use Node.js 22+ and host your own [TON Connect manifest](https://docs.ton.org/applications/ton-connect/get-started) over public HTTPS. Never borrow another dApp's identity. Install the optional SDK once:

```sh
npm install --prefix "$HOME/.local/share/tgharness/ton-connect" --ignore-scripts --save-exact @tonconnect/sdk@5.1.2
# Replace with the URL of your own manifest.
MANIFEST='https://your-domain.example/tonconnect-manifest.json'
# Pair, match the expected wallet address and disconnect. No payment request.
tgharness money "$ADDRESS" --manifest "$MANIFEST"
```

For an intentional, irreversible mainnet payment, run `tgharness money "$ADDRESS" --manifest "$MANIFEST" --to "$RECIPIENT" --grams 0.25`. The operator must confirm locally. Open the private link in Telegram Money and check your manifest and account. Do not share the pairing link. The process uses the [Telegram entry](https://github.com/ton-blockchain/wallets-list/blob/main/wallets-v2.json) (`t.me/sendgrams`, `tonbridge.telegram.org`), not a wallet bot. Each invocation uses a fresh in-memory connection. The expected mainnet sender must match before the SDK requests a transaction. Compare the full recipient, value and fees again **in the wallet** before you sign. Reject any mismatch.

Only the wallet can sign and broadcast. Signing is not a settlement receipt. Check the chain and connected apps after interruption or cancellation; never retry automatically. This integration requires Telegram Money availability on your device. Offline checks do not verify live pairing or settlement.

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
