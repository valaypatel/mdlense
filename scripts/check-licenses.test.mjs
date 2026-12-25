import { describe, expect, it } from "vitest";
import { loadPolicy, satisfies, violations } from "./check-licenses.mjs";

const policy = loadPolicy();
const allowed = new Set(policy.allowed);
const ok = (expression) => satisfies(expression, allowed);

describe("satisfies", () => {
  it("accepts one allowed license", () => {
    expect(ok("MIT")).toBe(true);
    expect(ok("MPL-2.0")).toBe(true);
  });

  it("rejects the copyleft and source-available licenses the project bans", () => {
    for (const license of ["GPL-3.0-only", "GPL-2.0-or-later", "AGPL-3.0-only", "SSPL-1.0", "LGPL-3.0-only", "FSL-1.1-MIT"]) {
      expect(ok(license), license).toBe(false);
    }
  });

  it("rejects a missing or unknown license", () => {
    expect(ok("Unknown")).toBe(false);
    expect(ok("")).toBe(false);
    expect(ok("UNLICENSED")).toBe(false);
  });

  it("lets OR pick any allowed side", () => {
    expect(ok("MIT OR GPL-3.0-or-later")).toBe(true);
    expect(ok("(MPL-2.0 OR Apache-2.0)")).toBe(true);
    expect(ok("GPL-2.0-only OR AGPL-3.0-only")).toBe(false);
  });

  it("needs every side of AND", () => {
    expect(ok("MIT AND Zlib")).toBe(true);
    expect(ok("MIT AND GPL-3.0-only")).toBe(false);
  });

  it("binds AND tighter than OR", () => {
    expect(ok("GPL-3.0-only AND MIT OR ISC")).toBe(true);
    expect(ok("GPL-3.0-only AND (MIT OR ISC)")).toBe(false);
  });

  it("judges WITH by its license", () => {
    expect(ok("Apache-2.0 WITH LLVM-exception")).toBe(true);
    expect(ok("GPL-2.0-only WITH Classpath-exception-2.0")).toBe(false);
  });

  it("refuses an expression it cannot read", () => {
    expect(() => ok("MIT OR")).toThrow(/cannot read/);
    expect(() => ok("(MIT")).toThrow();
  });
});

describe("violations", () => {
  const empty = {};
  const pkg = (name) => ({ name, versions: ["1.0.0"] });

  it("reports a banned package and where it ships", () => {
    const all = { MIT: [pkg("fine")], "GPL-3.0-only": [pkg("copyleft")] };
    const prod = { MIT: [pkg("fine")], "GPL-3.0-only": [pkg("copyleft")] };
    expect(violations(all, prod, policy)).toEqual([{ name: "copyleft", version: "1.0.0", license: "GPL-3.0-only", scope: "prod" }]);
  });

  it("excuses the listed packages in their scope", () => {
    const all = { "FSL-1.1-MIT": [pkg("@sentry/cli")], Unknown: [pkg("khroma")] };
    expect(violations(all, { Unknown: [pkg("khroma")] }, policy)).toEqual([]);
  });

  it("does not excuse a dev exception for a package that ships", () => {
    const all = { "FSL-1.1-MIT": [pkg("@sentry/cli")] };
    const found = violations(all, all, policy);
    expect(found.map((f) => `${f.name}:${f.scope}`)).toEqual(["@sentry/cli:prod"]);
  });

  it("reports a license it cannot read instead of passing it", () => {
    const all = { "MIT OR": [pkg("garbled")] };
    expect(violations(all, empty, policy).map((f) => f.name)).toEqual(["garbled"]);
  });

  it("does not excuse another license of an excused package", () => {
    const all = { "GPL-3.0-only": [pkg("khroma")] };
    expect(violations(all, empty, policy)).toHaveLength(1);
  });
});
