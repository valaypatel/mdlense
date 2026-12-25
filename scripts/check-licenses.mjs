#!/usr/bin/env node
// License gate for the npm tree. Reads `pnpm licenses list --json` and fails when a package's
// license is not allowed by scripts/license-policy.json, or is missing. The Rust tree is checked by
// `cargo deny` with src-tauri/deny.toml, with the same allow list.
//
//   node scripts/check-licenses.mjs            check the whole tree, development packages included
//
// An exception names one package, one license and a scope: "prod" for a package that ships, "dev" for
// one used only to build. A "dev" exception does not cover a package that is also a production
// dependency.

import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";


export const loadPolicy = () => JSON.parse(readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), "license-policy.json"), "utf8"));

/** Splits "(MIT OR Apache-2.0) AND Zlib" into tokens. */
function tokens(expression) {
  return expression.match(/\(|\)|[^\s()]+/g) ?? [];
}

/**
 * True when an SPDX expression can be satisfied with allowed licenses only. OR needs one allowed
 * side, AND needs both. "X WITH exception" is judged by X.
 */
export function satisfies(expression, allowed) {
  const list = tokens(expression ?? "");
  let at = 0;
  const peek = () => list[at];
  const take = () => list[at++];

  function atom() {
    const token = take();
    if (token === "(") {
      const value = or();
      if (take() !== ")") throw new Error(`unbalanced parentheses in "${expression}"`);
      return value;
    }
    if (token === undefined || token === ")" || token === "AND" || token === "OR") {
      throw new Error(`cannot read "${expression}"`);
    }
    if (peek() === "WITH") {
      take();
      take();
    }
    return allowed.has(token.replace(/\+$/, "")) && !/^(A?GPL|LGPL|SSPL)/i.test(token);
  }
  function and() {
    let value = atom();
    while (peek() === "AND") {
      take();
      const right = atom();
      value = value && right;
    }
    return value;
  }
  function or() {
    let value = and();
    while (peek() === "OR") {
      take();
      const right = and();
      value = value || right;
    }
    return value;
  }

  if (list.length === 0) return false;
  const result = or();
  if (at !== list.length) throw new Error(`cannot read "${expression}"`);
  return result;
}

/** Packages that break the policy: `[{ name, version, license, scope }]`. */
export function violations(all, prod, policy) {
  const allowed = new Set(policy.allowed);
  const shipped = new Set();
  for (const group of Object.values(prod)) for (const pkg of group) shipped.add(pkg.name);
  const found = [];
  for (const [license, group] of Object.entries(all)) {
    for (const pkg of group) {
      const scope = shipped.has(pkg.name) ? "prod" : "dev";
      let ok = false;
      try {
        ok = satisfies(license, allowed);
      } catch {
        ok = false;
      }
      if (ok) continue;
      const excused = policy.exceptions.some(
        (e) => e.package === pkg.name && e.license === license && e.scope === scope,
      );
      if (!excused) found.push({ name: pkg.name, version: (pkg.versions ?? []).join(", "), license, scope });
    }
  }
  return found.sort((a, b) => a.name.localeCompare(b.name));
}

function pnpmLicenses(flags) {
  return JSON.parse(execFileSync("pnpm", ["licenses", "list", "--json", ...flags], { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 }));
}

function main() {
  const found = violations(pnpmLicenses([]), pnpmLicenses(["--prod"]), loadPolicy());
  if (found.length === 0) {
    console.log("npm licenses: every package is allowed");
    return;
  }
  console.error(`npm licenses: ${found.length} package(s) break scripts/license-policy.json`);
  for (const f of found) console.error(`  ${f.name}@${f.version}  ${f.license}  (${f.scope})`);
  console.error("Allow a license in the policy only after the owner agrees. Never allow GPL, AGPL, SSPL or an unknown license.");
  process.exit(1);
}

// Both real paths, since Node runs a symlink by its target unless told to keep it; a name that is no file (`-`) is never this one.
const entry = process.argv[1] && existsSync(process.argv[1]) ? realpathSync(process.argv[1]) : undefined;
if (entry === realpathSync(fileURLToPath(import.meta.url))) main();
