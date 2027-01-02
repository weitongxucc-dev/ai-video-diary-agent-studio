set -eu
sh build.sh >build.log 2>&1
cd "$S"
for test in "$@"; do
 node --input-type=module < "$A/$test.mjs" > "$A/$test.txt" 2>&1 || { head -c 660 "$A/$test.txt";exit 1; }
 head -c 710 "$A/$test.txt"
done
