# Short recipes

Each line is a separate example, not a script. Choose **one** interface and only the needed operation. The example account, chat, topic and plan are fictitious. Use the user's authorized scope instead. Do not paste message text into a shell.

## Read a link or its conversation

For the message alone, use `inspect`. If the request needs surrounding replies, start directly with `context`. Do not resolve first unless the destination itself is in question. A comment link may require a second grant for its discussion group. Do not substitute the channel post.

```bash
tgharness --agent --json --compact --account work inspect 'https://t.me/example/7/42'
tgharness --agent --json --compact --account work --view detail context 'https://t.me/example/7/42' --parents 2 --around 1
```

MCP examples show the name and arguments for a host tool call, not JSON-RPC frames. Use `ref` for `tg_inspect` and `link` for `tg_context`.

```jsonl
{"name":"tg_inspect","arguments":{"account":"work","ref":"https://t.me/example/7/42"}}
{"name":"tg_context","arguments":{"account":"work","link":"https://t.me/example/7/42","parents":2,"around":1,"view":"detail"}}
```

Read `text`, `caption` and `rich_text`; report `rich_partial` or `data.unavailable`. Use `bundle` for split messages. Only `parents` traces replies; `sequence_ids` indicates adjacency.

## Scan or check a second term near a hit

For “latest five”, take one brief page. For “look for میکنم near message 42 in topic 7 without sending the term”, search two visible messages on each side, excluding the anchor. This is a Telegram history fetch, **not** an offline archive. An empty result covers only that window. Never widen silently.

```bash
tgharness --agent --json --compact --account work --view brief search -1001234567890 میکنم --local --near 42 --before 2 --after 2 --topic 7
tgharness --agent --json --compact --account work limits
```

```jsonl
{"name":"tg_history","arguments":{"account":"work","chat_id":"-1001234567890","limit":5,"view":"brief"}}
{"name":"tg_search","arguments":{"account":"work","chat_id":"-1001234567890","query":"میکنم","local":true,"near":42,"before":2,"after":2,"topic":7}}
```

On a supported read, apply a suggested smaller page only within the same request. Stop on `ITEM_TOO_LARGE`; a smaller row count cannot split an item. Token ceilings cover the compact envelope, not host text or the next page. Check `meta.has_more` and `meta.truncated`. Use `refs:true` / `--refs` only for follow-ups. Short refs can expire or be connection-local; do not guess replacements.

## Preview or recover, never replay

**Check the active tool schema first.** The MCP example below assumes `preview` or `reviewed` mode. In `auto`, it sends immediately unless you add `"dry_run":true` to `arguments`. Never use a live write to test the mode.

For a requested Telegram reply, verify the sender first. These previews may read Telegram and store a local plan; **pending means not sent**. For a wording suggestion only, compose locally instead. Use the original `data.plan_id` in place of `PLAN_ID` for a receipt; never create another preview to check an old outcome.

```bash
tgharness --agent --json --compact --account work send @example "Thanks" --reply-to 42 --topic 7 --dry-run
tgharness --agent --json --compact receipt PLAN_ID
```

```jsonl
{"name":"tg_send","arguments":{"account":"work","chat_id":"-1001234567890","text":"Thanks","reply_to_message_id":42,"topic":7}}
{"name":"tg_receipt","arguments":{"account":"work","chat_id":"-1001234567890","plan_id":"PLAN_ID"}}
```

MCP requires a matching grant and write profile. Use the original connection, account and target for receipts. If the receipt tool is unavailable, stop for operator verification. A timeout or missing receipt does not prove non-delivery.
