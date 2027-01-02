import { spawnSync } from "node:child_process";
import { realpathSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const guard = join(dirname(realpathSync(fileURLToPath(import.meta.url))), "hooks/timer-guard");

export default {
  id: "agent-defaults",
  async setup(context) {
    await context.tool.hook("execute.before", ({ tool, input }) => {
      if (tool !== "bash" && tool !== "shell") return;
      const payload = JSON.stringify({ tool_name: "Bash", tool_input: input });
      const result = spawnSync(guard, { input: payload, encoding: "utf8", timeout: 5000 });
      if (result.stdout) throw new Error(JSON.parse(result.stdout).hookSpecificOutput.permissionDecisionReason);
    });
  },
};
