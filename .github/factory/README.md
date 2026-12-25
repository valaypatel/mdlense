# Factory actions (vendored)

A copy of the merge, pick, notify and context actions of the AI software factory, so this
repository does not need to call a private repository. Do not edit these files here.

- Source: valaypatel/ai-software-factory, release v0.7.0, commit f6f83d9d016018bd669e568d0b8dfd5528c50247
- `actions/<name>/action.yml` is the composite action. `scripts/` holds what the actions run.
- The only change from the source: each action reaches its script at `../../scripts/`
  instead of `../../../scripts/`.
- To update, copy the same files from a newer release and change the commit above.
