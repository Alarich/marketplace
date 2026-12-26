# Empty restic stores

Two stores for the drive-backup tests: `repo` without a password, `encrypted` with `test-password`.

`restic init` made them. Their keys were then saved again with the weakest scrypt settings (N=2, r=1, p=1), so restic opens them at once instead of after half a second. They protect nothing.
