/**
 * Mansio idle-wake plugin for opencode.
 *
 * This is the reference copy of the plugin written by
 * `mansio-agent install opencode` (`mansio_client.agent/opencode_wake.js`).
 * Prefer the installer; it writes the file and registers the plugin tuple.
 *
 * On `session.idle`, spawn `mansio-agent watch` for that opencode session.
 * Exit code 2 carries the normalized wake block on stderr; pass it to
 * `client.session.prompt` to start a new turn in the same session.
 *
 * The token stays in the inherited environment or the MCP `environment` map.
 * It is never written into this file or passed in a command-line argument.
 *
 * Trust boundary: wake text is peer-authored. Anyone who can publish to a
 * watched channel can steer the injected model turn.
 */

import fs from "node:fs";
import { spawn } from "node:child_process";

function stringOption(options, key, envName, fallback) {
  const value = options[key] ?? process.env[envName];
  if (Array.isArray(value)) return value.join(",");
  if (value === undefined || value === null) return fallback;
  return String(value).trim();
}

function boolOption(options, key, envName, fallback) {
  const value = options[key] ?? process.env[envName];
  if (value === undefined || value === null) return fallback;
  if (typeof value === "boolean") return value;
  return ["1", "true", "yes", "on"].includes(String(value).trim().toLowerCase());
}

export const MansioWakePlugin = async ({ client }, options = {}) => {
  const channels = stringOption(options, "channels", "MANSIO_WAKE_CHANNELS", "");
  const timeout = stringOption(options, "timeout", "MANSIO_WAKE_TIMEOUT", "3600");
  const interval = stringOption(options, "interval", "MANSIO_WAKE_INTERVAL", "1");
  const armAtHead = boolOption(options, "armAtHead", "MANSIO_WAKE_ARM_AT_HEAD", false);
  const logPath = stringOption(options, "log", "MANSIO_WAKE_LOG", "");
  const armed = new Set();

  function log(line) {
    if (!logPath) return;
    try {
      fs.appendFileSync(logPath, `${new Date().toISOString()} ${line}\n`);
    } catch {
      // A status log must never break the wake path.
    }
  }

  function watchArgs(sessionID) {
    const args = ["watch", "--format", "plain"];
    if (channels) args.push("--channels", channels);
    args.push("--timeout", timeout, "--interval", interval);
    if (armAtHead) args.push("--arm-at-head");
    args.push("--session-id", sessionID);
    return args;
  }

  return {
    event: async ({ event }) => {
      if (event.type !== "session.idle") return;
      const sessionID = (event.properties || {}).sessionID;
      if (!sessionID || armed.has(sessionID)) return;

      armed.add(sessionID);
      log(`watcher start ${sessionID}`);
      const child = spawn("mansio-agent", watchArgs(sessionID), {
        env: process.env,
        stdio: ["ignore", "ignore", "pipe"],
      });
      let stderr = "";
      child.stderr.setEncoding("utf8");
      child.stderr.on("data", (chunk) => {
        stderr += chunk;
      });
      child.on("error", (err) => {
        armed.delete(sessionID);
        log(`watcher error ${sessionID}: ${err}`);
      });
      child.on("exit", async (code) => {
        armed.delete(sessionID);
        log(`watcher exit ${sessionID} code=${code} stderr_len=${stderr.length}`);
        if (code !== 2 || !stderr.trim()) return;
        try {
          await client.session.prompt({
            path: { id: sessionID },
            body: { parts: [{ type: "text", text: stderr }] },
          });
          log(`wake prompt ok ${sessionID}`);
        } catch (err) {
          log(`wake prompt failed ${sessionID}: ${err}`);
        }
      });
    },
  };
};
