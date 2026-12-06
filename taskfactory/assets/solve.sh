#!/bin/bash
# Oracle: apply the reference implementation at the base commit.
set -euo pipefail
cd /app
git apply --whitespace=nowarn /solution/solution.patch || patch -p1 < /solution/solution.patch
