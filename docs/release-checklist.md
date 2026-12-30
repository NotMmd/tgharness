# Release checklist

## Offline package gate

- [ ] Freeze a clean revision. Confirm package, lock, installed `--version` and
  bundled skill agree. Record the public branch and tag separately. Run the
  [command migration check](migration.md#command-compatibility) before cutover.
- [ ] Build in a fresh, tracked-only export: `uv lock --check` then `uv build`.
  Build the wheel from the sdist, inspect both file lists, license and entry
  point. Reject local state, secrets, session artifacts and developer paths.
  Record SHA-256 checksums. No upload, release tag or bootstrap during this gate.
- [ ] In clean environments install the actual wheel, not the checkout. Verify
  `--version`, `--agent --compact examples history` and `python -m pip check`
  or `uv pip check`. Use Python 3.10, 3.11 and 3.12 for the base CLI. Verify
  isolated imports and no implicit MCP, Pillow, PyAV or tokenizer dependency.
- [ ] Run `python -I -m unittest discover -s tests -p 'test_release_contract.py'`
  and repeat for `test_fork_contract.py` and `test_ipc_version.py`. Install
  the MCP extra on 3.11 and 3.12. Run `test_mcp_compat.py` without skips.
  Run the complete suite with all extras and prepared public ranks offline.
- [ ] Check the bundled skill's offline CLI/MCP examples and the installer against
  isolated agent homes. Verify custom files and hidden files survive in a private
  backup, failure restores the previous skill and linked destinations are refused.
- [ ] Verify `tgharness/core/money.cjs` in both artifacts and `tests/ton_connect.cjs`
  in the source archive. Run the offline TON Connect checks and isolated Chromium
  smoke test separately; neither is a live wallet or Telegram check.
- [ ] Rehearse rollback without a Telegram connection. Record unsupported
  switches, opt-in permissions and measured regressions. Check the
  [release notes](../CHANGELOG.md) against the actual artifacts.
- [ ] Obtain separate approval for publishing **and** for any migration of
  the personal CLI or service. Passing this checklist does not authorize either.

### Clean Python 3.12 installs with uv

Use `uv sync --locked --compile-bytecode --extra mcp --no-editable` before
starting the isolated stdio checks. PyroTGFork 2.2.24.1 generated docstrings
can emit five invalid-escape `SyntaxWarning`s on first import under 3.12.
In a cold environment this can fail the fixture's empty-stderr check even if
the requests succeed. Precompile dependencies at install time, as pip normally
does. Do not silence warnings or weaken the stderr assertion. A warm rerun alone
does not verify the cold install path.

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
