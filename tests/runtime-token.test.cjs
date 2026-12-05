const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { ensureInstallationToken } = require("../apps/desktop/electron/runtime-token.cjs");

function isolatedHome(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "moss-token-test-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  return home;
}

for (const oldToken of [undefined, "", "moss-desktop-dev\n"]) {
  test(`token migration generates 32 random bytes for ${JSON.stringify(oldToken)}`, (t) => {
    const home = isolatedHome(t);
    const tokenPath = path.join(home, "token");
    if (oldToken !== undefined) fs.writeFileSync(tokenPath, oldToken, { mode: 0o644 });
    const operations = [];
    const wrappedFs = new Proxy(fs, {
      get(target, name) {
        if (["openSync", "writeFileSync", "fsyncSync", "renameSync"].includes(name)) {
          return (...args) => { operations.push([name, ...args]); return target[name](...args); };
        }
        return target[name];
      },
    });
    const token = ensureInstallationToken(home, { fileSystem: wrappedFs });
    assert.match(token, /^[a-f0-9]{64}$/);
    assert.equal(fs.readFileSync(tokenPath, "utf8").trim(), token);
    assert.equal(fs.statSync(tokenPath).mode & 0o777, 0o600);
    assert.equal(ensureInstallationToken(home), token);
    const rename = operations.find((operation) => operation[0] === "renameSync");
    assert.equal(rename[2], tokenPath);
    assert.notEqual(rename[1], tokenPath);
    assert.equal(operations.find((operation) => operation[0] === "openSync")[2], "wx");
    assert.ok(operations.findIndex((operation) => operation[0] === "fsyncSync") < operations.indexOf(rename));
    assert.deepEqual(fs.readdirSync(home), ["token"]);
  });
}

test("existing non-default token survives and its permissions are repaired", (t) => {
  const home = isolatedHome(t);
  const tokenPath = path.join(home, "token");
  fs.writeFileSync(tokenPath, "existing-private-install-token\n", { mode: 0o644 });
  const token = ensureInstallationToken(home, { randomBytes: () => { throw new Error("must not rotate"); } });
  assert.equal(token, "existing-private-install-token");
  assert.equal(fs.statSync(tokenPath).mode & 0o777, 0o600);
});

test("independent installations have different tokens", (t) => {
  assert.notEqual(ensureInstallationToken(isolatedHome(t)), ensureInstallationToken(isolatedHome(t)));
});

test("failed atomic replacement keeps the original token and removes its temporary file", (t) => {
  const home = isolatedHome(t);
  fs.writeFileSync(path.join(home, "token"), "moss-desktop-dev");
  const fileSystem = new Proxy(fs, {
    get(target, name) {
      if (name === "renameSync") return () => { throw new Error("simulated disk error"); };
      return target[name];
    },
  });
  assert.throws(() => ensureInstallationToken(home, { fileSystem }), /simulated disk error/);
  assert.equal(fs.readFileSync(path.join(home, "token"), "utf8"), "moss-desktop-dev");
  assert.deepEqual(fs.readdirSync(home), ["token"]);
});

test("token symlinks are rejected without reading or changing their targets", (t) => {
  const home = isolatedHome(t);
  const target = path.join(home, "unrelated");
  fs.writeFileSync(target, "other-secret", { mode: 0o644 });
  fs.symlinkSync(target, path.join(home, "token"));
  assert.throws(() => ensureInstallationToken(home), /普通文件/);
  assert.equal(fs.readFileSync(target, "utf8"), "other-secret");
  assert.equal(fs.statSync(target).mode & 0o777, 0o644);
});
