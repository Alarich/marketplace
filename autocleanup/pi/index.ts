import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { lstatSync } from "node:fs";
import { delimiter, isAbsolute, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  createBashToolDefinition,
  createLocalBashOperations,
  getAgentDir,
  SettingsManager,
  type ExtensionAPI,
} from "@earendil-works/pi-coding-agent";

const hook = fileURLToPath(new URL("../hooks/cleanup.py", import.meta.url));

function runHook(hook_event_name: "SessionStart" | "SessionEnd", session_id: string) {
  return spawnSync("python3", ["-I", hook], {
    input: JSON.stringify({ hook_event_name, session_id, client: "pi" }),
    encoding: "utf8",
    timeout: 5000,
  });
}

function privateDirectory(output: string): string | undefined {
  const path = output.replace(/\n$/, "");
  if (!isAbsolute(path) || /[\r\n\0]/.test(path)) return;
  const info = lstatSync(path, { throwIfNoEntry: false });
  if (info?.isDirectory() && info.uid === process.getuid?.() && (info.mode & 0o777) === 0o700) {
    return path;
  }
}

export default function autocleanup(pi: ExtensionAPI) {
  if (process.platform !== "linux") return;

  let sessionId: string | undefined;
  let tmpdir: string | undefined;

  pi.on("session_start", (_event, ctx) => {
    if (sessionId) return;
    sessionId = randomUUID();
    try {
      const result = runHook("SessionStart", sessionId);
      if (result.status === 0) tmpdir = privateDirectory(result.stdout);
    } catch {
      // A missing or inaccessible directory leaves Pi's usual shell in place.
    }
    if (!tmpdir) return;

    const settings = SettingsManager.inMemory(pi.getSettings());
    pi.registerTool({
      ...createBashToolDefinition(ctx.cwd, {
        commandPrefix: settings.getShellCommandPrefix(),
        shellPath: settings.getShellPath(),
        spawnHook: (context) => tmpdir
          ? { ...context, env: { ...context.env, TMPDIR: tmpdir } }
          : context,
      }),
      defaultActive: false,
    });
  });

  pi.on("user_bash", () => {
    const directory = tmpdir;
    if (!directory) return;
    const settings = SettingsManager.inMemory(pi.getSettings());
    const local = createLocalBashOperations({ shellPath: settings.getShellPath() });
    return {
      operations: {
        exec(command, cwd, options) {
          // Supplying an env bypasses Pi's default addition of its bin directory.
          const env = { ...(options.env ?? process.env), TMPDIR: directory };
          const bin = join(getAgentDir(), "bin");
          const pathKey = Object.keys(env).find((key) => key.toLowerCase() === "path") ?? "PATH";
          const path = (env[pathKey] ?? "").split(delimiter).filter(Boolean);
          if (!path.includes(bin)) path.unshift(bin);
          return local.exec(command, cwd, { ...options, env: { ...env, [pathKey]: path.join(delimiter) } });
        },
      },
    };
  });

  pi.on("session_shutdown", () => {
    const id = sessionId;
    sessionId = undefined;
    tmpdir = undefined;
    if (id) runHook("SessionEnd", id);
  });
}
