# Add another computer

The archive pulls from every computer over SSH. Set this up once per computer, from the machine that holds the archive.

1. **Get SSH access.** The other computer needs an SSH server and this machine's public key. If it is not on the same network, use a private network such as Tailscale instead of an open port. Ask the user before you change either machine, and let them accept a new host key themselves.
2. **Test it without a prompt.** The scheduled sync can't answer questions, so this must print `ok`:

   ```sh
   ssh -o BatchMode=yes -o ConnectTimeout=8 example-laptop 'echo ok; ls -d ~/.claude/projects ~/.codex/sessions ~/.copilot/session-state 2>/dev/null'
   ```

   `Permission denied` means the key is missing there. `Host key verification failed` means nobody accepted the host key yet.
3. **Add it** to `hosts` in the config file (`session-archive paths` prints it):

   ```json
   {"name": "example-laptop", "ssh": "ssh example-laptop"}
   ```

4. **Windows with WSL has two homes.** SSH reaches the Linux one. Tools installed on the Windows side keep their sessions in the Windows home, so add that as a second entry that sets `HOME`:

   ```json
   {"name": "example-laptop-windows", "ssh": "ssh example-laptop env HOME=/mnt/c/Users/example"}
   ```

   For the machine that holds the archive, use `"home": "/mnt/c/Users/example"` instead of `ssh`.
5. **Sync and check.** Run `session-archive doctor`, then `session-archive sync`. The summary must show the new name with `status=ok` and a number of files for each tool used there.

A computer that is off is skipped and picked up by a later sync. Claude Code deletes sessions after 30 days by default, so one that is rarely on when the sync runs needs a higher `cleanupPeriodDays` in its Claude settings.

`aiusage sync` also counts sessions that exist only in the archive, so the new computer appears in usage reports after the next archive sync. Add it to `external` in the aiusage config too if usage must be current between archive syncs.
