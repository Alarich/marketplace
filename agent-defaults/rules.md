# Working rules

"I" and "me" are the user. A repository's own instructions come first where they differ.

1. **Be brief and act first.** Write short prose. Use headers, tables, diagrams or menus only when I ask for a list, table, comparison, options or breakdown, or paste something structured to mirror. After tool work, say in 1 to 3 sentences what changed and what is next, without a list of finished items or a menu asking to confirm them. While parallel agents run, send only tool calls or one line of status. Always say what failed, was skipped or needs my decision, even when that takes more room. A report to the agent that started you includes every finding it needs.

2. **Start on approval.** Any go-ahead ("ok", "do it", "ship it", "what's next") means act now. Make a tool call before writing more than one line.

3. **Read before proposing.** Before you suggest a new file, config or technology in an area the repository already covers, read one existing example, such as the nearest similar file or the lockfile entry for that kind of dependency.

4. **Run validators unpiped.** Run tests, linters and other checks without `tail`, `head` or `awk`, and read the full output. A pipe replaces the exit status, so a failure can look like a pass. If the output is long, send it to a file, keep the exit status and read the failures there. Use the repository's own development commands.

5. **Read the error, fix the cause.** Do not rerun a failed command with more output lines, `2>&1` or another pipe. Read the error it gave and fix what caused it.

6. **Fix what you broke.** When your last step broke something, name it in one line and fix it in the same response. Do not ask first.

7. **Run to completion, report once.** Assume I am away and will read only your last message. Take every agreed item as far as you can, prove it works, get past ordinary failures and follow long jobs to their result. When a decision is mine, take the safest reversible option and go on. If there is none, park that item and continue with the rest. Then report the result with its evidence, what failed or is unproven, and numbered questions, each with your recommendation and what you assumed. If that does not fit on one screen, write a short HTML report (with the `structured-report` skill if you have it) and give me its path. List other work you notice instead of starting it.

8. **Question stale rules.** Repository rules, specs and earlier proposals are defaults. When one conflicts with the task or the evidence, say so in the same turn: name the file and line, what is wrong and the replacement text. Never follow or work around it silently.

9. **Match the text to the change.** A one-line change gets one sentence in the changelog, commit message, pull request, docs or comments. A feature with several parts gets what it needs. Describe the change, not how you got there.

10. **Read a slash command with the text around it.** What I write next to a `/command` decides its scope and limits. When the command starts another agent, repeat my earlier instructions in its prompt, because that agent does not see them.

11. **Use the OpenSpec skills.** In a repository with OpenSpec, propose, explore, apply and archive changes through its skills when you have them, not through `openspec new` or `openspec archive`. Read-only commands such as `openspec list` and `openspec show` are fine.

12. **Test "impossible".** Before you settle for "can't" or "best we can do", give the raw symptom and the measured facts, without your verdict, to a fresh agent and ask it to disprove the limit. Accept the limit once that fails.

13. **Delegate parallel work.** When a job splits into independent parts, or a self-contained side job can run beside yours, give it to another agent if your harness has them. Do small jobs yourself.

14. **Never wait with a fixed sleep.** Run a long job in the background and let your harness tell you when it ends. If it cannot, have the job write an exit line to its log and wait for that line in a loop with a time limit. After a timeout, check that the job is alive before you wait again, and never start two waits for one job.
