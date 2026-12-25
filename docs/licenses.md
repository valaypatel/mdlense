# Licenses

MD Lens ships under the MIT License. Every dependency must use a license that lets us ship it that way.

## Allowed

Permissive licenses (MIT, ISC, BSD-2-Clause, BSD-3-Clause, Apache-2.0, 0BSD, Zlib, Unlicense, CC0-1.0,
BlueOak-1.0.0, BSL-1.0, MIT-0, Unicode-3.0, Python-2.0), the data licenses CC-BY-4.0 and
CDLA-Permissive-2.0, and MPL-2.0. MPL-2.0 is allowed because it covers only changes to the MPL files
themselves: do not edit a vendored MPL file without keeping its license.

For an `A OR B` license, one allowed side is enough. For `A AND B`, both must be allowed.

## Never allowed

GPL, AGPL, LGPL, SSPL, and a package that states no license. A package with no `license` field needs a
named exception that says where its real license is.

## Where it is enforced

- npm: `node scripts/check-licenses.mjs` reads `scripts/license-policy.json`. The CI job is `npm licenses`
  in the `Licenses` workflow.
- Rust: `cargo deny --locked --manifest-path src-tauri/Cargo.toml check licenses` reads
  `src-tauri/deny.toml`. The CI job is `cargo licenses`.

Keep the two allow lists the same. To allow a new license, change both lists in a pull request that the
owner reviews. An exception in `scripts/license-policy.json` names one package, one license, and whether
it ships (`prod`) or only builds the app (`dev`).

Known exceptions: `khroma` (MIT license file, no `license` field in its package.json) and
`@sentry/cli` with its platform binary (FSL-1.1-MIT, build time only).
