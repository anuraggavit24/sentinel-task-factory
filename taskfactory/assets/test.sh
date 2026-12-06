#!/bin/bash
# Verifier for a taskfactory task (Harbor copies tests/ to /tests after the agent runs).
#  1. restore the repository's original tests and test config from the base commit
#  2. add the hidden feature tests and the tamper canary
#  3. run pytest as an unprivileged user that cannot read the grading lists
#  4. grade: any regression failure -> 0.0, else share of feature tests passing
set -uo pipefail

LOGS=/logs/verifier
mkdir -p "$LOGS"
echo 0 > "$LOGS/reward.txt"

SECRET=/var/tf-grade
rm -rf "$SECRET" && mkdir -p "$SECRET" && chmod 700 "$SECRET"
cp /tests/fail_to_pass.json /tests/pass_to_pass.json /tests/canary.json /tests/grade.py "$SECRET"/

RUNTIME=/opt/tf
rm -rf "$RUNTIME" && mkdir -p "$RUNTIME"
cp /tests/tf_recorder.py /tests/pytest.ini "$RUNTIME"/
chmod -R a+rX "$RUNTIME"

cd /app || exit 0

# 1. original tests + config, whatever the agent did to them
rm -rf /app/@@TESTDIR@@
tar -xzf /tests/pristine_tests.tar.gz -C /app
find /app -name conftest.py -not -path '/app/@@TESTDIR@@/*' -delete 2>/dev/null
# interpreter start-up hooks and module shadows an agent could plant
find /app \( -name 'sitecustomize.py' -o -name 'usercustomize.py' -o -name '*.pth' \) -delete 2>/dev/null
rm -rf /app/pytest.py /app/_pytest /app/pytest /app/pytest.ini /app/tox.ini /app/src/pytest.py /app/src/_pytest 2>/dev/null

# 2. hidden feature tests and canary
cp /tests/feature/*.py /app/@@TESTDIR@@/

chmod -R a+rX /app 2>/dev/null || true

OUT=/tmp/tf-out
rm -rf "$OUT" && mkdir -p "$OUT" && chmod 777 "$OUT"
chmod 700 /tests 2>/dev/null || true

TARGET="${TF_ONLY:-/app/@@TESTDIR@@}"
RUNAS=()
if id tfrunner >/dev/null 2>&1 && command -v setpriv >/dev/null 2>&1; then
  RUNAS=(setpriv --reuid=tfrunner --regid=tfrunner --init-groups)
fi

# 3. run with `python -P` (the working directory is NOT put on sys.path, so nothing in
#    /app can shadow pytest or the stdlib) and plugin autoload off: only our recorder
#    plugin is loaded
cd /app
timeout 1500 "${RUNAS[@]}" env -i PATH="$PATH" HOME=/tmp LANG=C.UTF-8 \
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 \
  PYTHONPATH="$RUNTIME" TF_RECORD="$OUT/results.json" \
  python -P -m pytest -c "$RUNTIME/pytest.ini" --rootdir=/app -p tf_recorder \
  -p no:cacheprovider -q $TARGET > "$LOGS/pytest.log" 2>&1
echo "pytest exit: $?" >> "$LOGS/pytest.log"

cp "$OUT/results.json" "$LOGS/results.json" 2>/dev/null || true

# 4. grade
python "$SECRET/grade.py" --results "$OUT/results.json" \
  --f2p "$SECRET/fail_to_pass.json" --p2p "$SECRET/pass_to_pass.json" \
  --canary "$SECRET/canary.json" --out "$LOGS/reward.txt" --report "$LOGS/grading.json"
exit 0
