/**
 * Minimal Mansio idle-wake plugin for opencode.
 *
 * Verified against opencode 1.19.0 on 2026-12-05. See
 * design/OPENCODE_AGY_WAKE_RESULT.md for the probe transcript and limits.
 *
 * On `session.idle`, spawn `mansio-agent watch` for exactly this opencode
 * session. When the watcher exits with code 2, its stderr is a normalized
 * Mansio wake block; pass it to `client.session.prompt` to start a new turn in
 * the same idle session.
 *
 * Trust boundary: the wake text is peer-authored. Anyone who can publish to a
 * watched channel can steer the injected model turn. Watch only channels whose
 * publishers are trusted; do not mix untrusted senders into a wake channel.
 *
 * Required environment:
 *   MANSIO_WAKE_CHANNELS   Comma-separated channels, e.g. coordination,tasks
 *
 * Optional environment:
 *   MANSIO_WAKE_TIMEOUT    Watcher timeout in seconds (default: 3600)
 *   MANSIO_WAKE_INTERVAL   Poll interval in seconds (default: 1)
 *   MANSIO_WAKE_LOG        Append-only status log path (default: disabled)
 *
 * MANSIO_URL, MANSIO_USER_ID, and MANSIO_TOKEN are inherited from the
 * opencode process environment and read by mansio-agent. Never put the token
 * in the plugin source or in a command-line argument.
 *
 * Limits:
 * - A watcher is armed only by a `session.idle` event. If the session sits
 *   idle past MANSIO_WAKE_TIMEOUT with no later idle event, a new message is
 *   not seen. Set a long timeout or add a re-arm loop.
 * - The injected turn ends with another `session.idle`. `armed` is cleared as
 *   soon as the watcher exits, before the prompt resolves, so it does not
 *   suppress a watcher on that idle. The shared cursor is what prevents the
 *   consumed batch from being delivered twice; the new watcher simply waits.
 *   A production plugin should still guard against re-waking on its own turn.
 * - The watcher ignores the agent's own messages (`include_own=False`), so a
 *   single-identity self-test will never wake.
 * - This was tested with a headless `opencode serve` session, not a TUI.
 * - There is no automated test for this example; the evidence is the manual
 *   probe in design/OPENCODE_AGY_WAKE_RESULT.md.
 */

import fs from "node:fs";
import { spawn } from "node:child_process";

const CHANNELS = (process.env.MANSIO_WAKE_CHANNELS || "").trim();
const TIMEOUT = process.env.MANSIO_WAKE_TIMEOUT || "3600";
const INTERVAL = process.env.MANSIO_WAKE_INTERVAL || "1";
const LOG = process.env.MANSIO_WAKE_LOG || "";

/** Sessions that currently have a watcher process. */
const armed = new Set();

function log(line) {
  if (!LOG) return;
  try {
    fs.appendFileSync(LOG, `${new Date().toISOString()} ${line}\n`);
  } catch {
    // A status log must never break the wake path.
  }
}

function watch(sessionID) {
  const child = spawn(
    "mansio-agent",
    [
      "watch",
      "--format",
      "plain",
      "--channels",
      CHANNELS,
      "--timeout",
      TIMEOUT,
      "--interval",
      INTERVAL,
      "--session-id",
      sessionID,
    ],
    {
      env: process.env,
      stdio: ["ignore", "ignore", "pipe"],
    },
  );

  let stderr = "";
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk) => {
    stderr += chunk;
  });
  return { child, stderr: () => stderr };
}

export const MansioWakePlugin = async ({ client }) => {
  if (!CHANNELS) {
    log("disabled: MANSIO_WAKE_CHANNELS is empty");
  }
  return {
    event: async ({ event }) => {
      if (event.type !== "session.idle" || !CHANNELS) return;
      const sessionID = (event.properties || {}).sessionID;
      if (!sessionID || armed.has(sessionID)) return;

      armed.add(sessionID);
      log(`watcher start ${sessionID}`);
      const { child, stderr } = watch(sessionID);

      child.on("error", (err) => {
        armed.delete(sessionID);
        log(`watcher error ${sessionID}: ${err}`);
      });

      child.on("exit", async (code) => {
        armed.delete(sessionID);
        const text = stderr();
        log(`watcher exit ${sessionID} code=${code} stderr_len=${text.length}`);
        if (code !== 2 || !text.trim()) return;
        try {
          await client.session.prompt({
            path: { id: sessionID },
            body: { parts: [{ type: "text", text }] },
          });
          log(`wake prompt ok ${sessionID}`);
        } catch (err) {
          log(`wake prompt failed ${sessionID}: ${err}`);
        }
      });
    },
  };
};
