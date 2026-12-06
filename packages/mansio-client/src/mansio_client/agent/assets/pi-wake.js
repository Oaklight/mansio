/**
 * Mansio idle-wake extension for pi.
 *
 * The extension listens on a local Unix socket named by
 * `MANSIO_PI_WAKE_SOCKET`. After `session_start`, each JSON line on that
 * socket is turned into one `pi.sendMessage` steer message. The Python
 * `PiWakeDriver` writes those lines; no user config file is read and no
 * interactive CLI session is started by the driver.
 *
 * Trust boundary: wake text is peer-authored. Anyone able to connect to the
 * socket can steer the injected model turn, hence the owner-only mode.
 */

import fs from "node:fs";
import net from "node:net";
import path from "node:path";

const SOCKET_ENV = "MANSIO_PI_WAKE_SOCKET";
const MAX_LINE_BYTES = 64000;

function socketPath() {
  const value = process.env[SOCKET_ENV];
  if (!value || !path.isAbsolute(value)) return null;
  return value;
}

function parseLine(line) {
  let value;
  try {
    value = JSON.parse(line);
  } catch {
    return null;
  }
  if (!value || typeof value.text !== "string" || !value.text.trim()) return null;
  if (Buffer.byteLength(value.text, "utf8") > MAX_LINE_BYTES) return null;
  if (value.tier !== undefined && typeof value.tier !== "string") return null;
  return value;
}

function removeStaleSocket(target) {
  try {
    const info = fs.lstatSync(target);
    if (!info.isSocket()) return false;
    fs.unlinkSync(target);
  } catch (err) {
    if (err && err.code === "ENOENT") return true;
    return false;
  }
  return true;
}

export default function mansioPiWake(pi) {
  const target = socketPath();
  let server = null;
  let started = false;

  async function deliver(wake) {
    try {
      await pi.sendMessage(
        {
          customType: "mansio-wake",
          content: [{ type: "text", text: wake.text }],
          display: true,
        },
        { triggerTurn: true, deliverAs: "steer" },
      );
    } catch (err) {
      console.error(`mansio pi wake: sendMessage failed: ${err}`);
    }
  }

  function startServer() {
    if (started || !target) return;
    started = true;
    if (!removeStaleSocket(target)) {
      console.error(`mansio pi wake: ${target} is not a removable socket`);
      return;
    }
    server = net.createServer((connection) => {
      connection.setEncoding("utf8");
      let buffer = "";
      connection.on("data", (chunk) => {
        buffer += chunk;
        if (Buffer.byteLength(buffer, "utf8") > MAX_LINE_BYTES) {
          buffer = "";
          connection.end();
          return;
        }
        let newline = buffer.indexOf("\n");
        while (newline !== -1) {
          const line = buffer.slice(0, newline);
          buffer = buffer.slice(newline + 1);
          const wake = parseLine(line);
          if (wake) void deliver(wake);
          newline = buffer.indexOf("\n");
        }
      });
      connection.on("error", (err) => {
        console.error(`mansio pi wake: socket connection error: ${err}`);
      });
    });
    server.on("error", (err) => {
      console.error(`mansio pi wake: socket server error: ${err}`);
    });
    try {
      fs.mkdirSync(path.dirname(target), { recursive: true, mode: 0o700 });
    } catch (err) {
      console.error(`mansio pi wake: cannot create socket directory: ${err}`);
      return;
    }
    server.listen(target, () => {
      try {
        fs.chmodSync(target, 0o600);
      } catch (err) {
        console.error(`mansio pi wake: cannot restrict socket mode: ${err}`);
      }
    });
  }

  function stopServer() {
    if (server) server.close();
    server = null;
    started = false;
  }

  pi.on("session_start", () => {
    startServer();
  });
  pi.on("session_shutdown", () => {
    stopServer();
  });
}
