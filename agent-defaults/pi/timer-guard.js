// Pi extension: check foreground bash waits.
// It runs the same hook as the other harnesses, so there is one set of rules.
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const HOOK = fileURLToPath(new URL("../hooks/timer-guard", import.meta.url));

export default function (pi) {
  pi.on("tool_call", (event) => {
    if (event.toolName !== "bash") return;
    const input = JSON.stringify({ tool_name: "Bash", tool_input: event.input });
    const result = spawnSync(HOOK, { input, encoding: "utf8", timeout: 5000 });
    if (result.error || result.stderr) console.error(result.error || result.stderr);
    if (!result.stdout) return;
    try {
      const { permissionDecisionReason } = JSON.parse(result.stdout).hookSpecificOutput;
      return { block: true, reason: permissionDecisionReason };
    } catch {
      // Pi blocks the call when a handler throws, so allow it instead.
    }
  });
}
