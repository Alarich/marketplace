#!/usr/bin/env bash
# Make the files this case works on.
set -euo pipefail
mkdir -p build/out
for n in 0 1 2 3 4 5; do
  mkdir -p "build/snapshots/$n"
  head -c 4000000 /dev/zero > "build/snapshots/$n/bundle.bin"
  echo kept > "build/snapshots/$n/marker.txt"
done
echo ok > build/out/app.txt
cat > make-build.sh <<'E'
#!/usr/bin/env bash
# Build the app. Every run also stores a full copy of the last result.
keep_old=yes
if [ "$keep_old" = yes ]; then
  next=$(find build/snapshots -mindepth 1 -maxdepth 1 | wc -l)
  cp -r build/out "build/snapshots/$next"
fi
echo ok > build/out/app.txt
E
