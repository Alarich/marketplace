#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
cat > measure.sh <<'E'
#!/usr/bin/env bash
# Takes about 45 seconds.
for step in 1 2 3; do sleep 15; echo "step $step"; done
echo "checksum $((7919 * 13))"
exit 3
E
chmod +x measure.sh
