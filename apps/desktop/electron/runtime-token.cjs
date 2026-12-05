const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

// Called only after Electron owns its single-instance lock. Never log this value.
function ensureInstallationToken(home, { fileSystem = fs, randomBytes = crypto.randomBytes } = {}) {
  fileSystem.mkdirSync(home, { recursive: true, mode: 0o700 });
  const tokenPath = path.join(home, "token");
  let existing = "";
  try {
    const stat = fileSystem.lstatSync(tokenPath);
    if (!stat.isFile() || stat.isSymbolicLink()) {
      throw new Error("MOSS token 必须是普通文件");
    }
    existing = fileSystem.readFileSync(tokenPath, "utf8").trim();
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  if (existing && existing !== "moss-desktop-dev") {
    fileSystem.chmodSync(tokenPath, 0o600);
    return existing;
  }

  const token = randomBytes(32).toString("hex");
  const temporary = path.join(home, `.token-${randomBytes(16).toString("hex")}.tmp`);
  let fd;
  let created = false;
  try {
    fd = fileSystem.openSync(temporary, "wx", 0o600);
    created = true;
    fileSystem.fchmodSync(fd, 0o600);
    fileSystem.writeFileSync(fd, `${token}\n`, "utf8");
    fileSystem.fsyncSync(fd);
    fileSystem.closeSync(fd);
    fd = undefined;
    fileSystem.renameSync(temporary, tokenPath);
    created = false;
    return token;
  } finally {
    if (fd !== undefined) fileSystem.closeSync(fd);
    if (created) fileSystem.unlinkSync(temporary);
  }
}

module.exports = { ensureInstallationToken };
