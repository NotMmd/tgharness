# Release checklist

## Limited live read gate

Do not run this as part of automatic CI. A successful check is evidence for
the specific builds, account scope and data sampled, not approval to deploy.

- [ ] Obtain authorization for a bounded read on one account and peer. Prefer
  Saved Messages. Check actual command help, configured account selection,
  file ownership, existing session holders, update mode and cooldown. Do not
  read credentials, copy session data, stop another owner or initiate login.
- [ ] Use the installed CLI for each build with its matching daemon. Keep the
  IPC socket private. Verify readiness, expected numeric self identity, peer
  and IPC transport. Prevent fallback to a second networked client. Never
  connect the two builds to the same session concurrently.
- [ ] Alternate versions with normal limits and deliberate spacing. Stop on
  the first restriction, ambiguity, partial result or unexpected data change.
  No sends, acknowledgements, button presses, subscriptions, downloads or
  account changes are needed. Release only the owner created for this trial;
  confirm it exited and the session is free before the next connection.
- [ ] Keep the same history arguments. Compare IDs in order, text, captions,
  reply targets and media types in memory. Record missing coverage as such.
  Never persist the rows, identity, private paths or response bodies.
- [ ] Compare full to full separately from opt-in projections. Record timing
  boundaries, raw sample counts, aggregate ranges, payload bytes and tokenizer.
  Do not label CLI counts as Telegram RPC counts, or output size as a bill.
  Keep synthetic throughput, launched CLI latency and model latency separate.
- [ ] Publish aggregate evidence and limitations in [benchmarks](benchmarks.md).
  Check rollback and re-confirm that the personal executable is unchanged.
