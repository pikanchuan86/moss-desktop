const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

function appOrigin(value) {
  try {
    const url = new URL(value);
    if (url.username || url.password) return "";
    if (url.protocol === "moss:" && url.hostname === "app" && !url.port) return "moss://app";
    if (url.protocol === "http:" || url.protocol === "https:") return url.origin;
  } catch (_) { /* invalid URLs are never trusted */ }
  return "";
}

function uiLocation(isDev, configuredUrl) {
  if (!isDev) return { url: "moss://app/", origin: "moss://app" };
  const url = new URL(configuredUrl || "http://127.0.0.1:5173");
  if (!["http:", "https:"].includes(url.protocol) ||
      !["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) ||
      url.username || url.password) {
    throw new Error("MOSS_UI_URL 必须是本机 HTTP(S) 地址");
  }
  return { url: url.href, origin: url.origin };
}

function isTrustedUrl(url, expectedOrigin) {
  return appOrigin(url) === expectedOrigin;
}

function assertTrustedSender(event, window, expectedOrigin) {
  const contents = window?.webContents;
  if (!contents || window.isDestroyed() || event.sender !== contents ||
      !event.senderFrame || event.senderFrame !== contents.mainFrame ||
      !isTrustedUrl(event.senderFrame.url, expectedOrigin)) {
    throw new Error("拒绝非本应用页面的 IPC 请求");
  }
}

function isExternalHttpUrl(value) {
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password;
  } catch (_) { return false; }
}

function inside(root, file) {
  const relative = path.relative(root, file);
  return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

// Resolve both lexical paths and symlinks; a packaged route can only read dist.
async function resolveAsset(urlString, distPath, fileSystem = fs) {
  if (appOrigin(urlString) !== "moss://app") throw new Error("Invalid origin");
  const rawPath = urlString.match(/^moss:\/\/[^/?#]+([^?#]*)/i)?.[1];
  if (rawPath === undefined) throw new Error("Invalid URL");
  const decoded = decodeURIComponent(rawPath || "/");
  if (decoded.includes("\\") || /[\u0000-\u001f\u007f]/.test(decoded) ||
      decoded.split("/").some((segment) => segment === ".." || segment === ".")) {
    throw new Error("Invalid asset path");
  }
  const root = await fileSystem.realpath(distPath);
  const target = path.resolve(root, `.${decoded === "/" ? "/index.html" : decoded}`);
  if (!inside(root, target)) throw new Error("Invalid asset path");
  const realTarget = await fileSystem.realpath(target);
  if (!inside(root, realTarget) || !(await fileSystem.stat(realTarget)).isFile()) {
    throw new Error("Invalid asset path");
  }
  return realTarget;
}

function createProtocolHandler(distPath, fetchFile, fileSystem = fs) {
  return async (request) => {
    if (!["GET", "HEAD"].includes(request.method)) return new Response(null, { status: 405 });
    try {
      const target = await resolveAsset(request.url, distPath, fileSystem);
      return await fetchFile(pathToFileURL(target).href, { method: request.method });
    } catch (_) {
      return new Response("Not found", { status: 404 });
    }
  };
}

module.exports = {
  appOrigin, uiLocation, isTrustedUrl, assertTrustedSender, isExternalHttpUrl,
  resolveAsset, createProtocolHandler,
};
