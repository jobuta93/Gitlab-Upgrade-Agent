#!/bin/bash
# Same logic as scripts/03_upgrade_hop.py::_service_recovery_loop_shell
# Usage: docker cp this file gitlab-ce-17:/tmp/ && docker exec gitlab-ce-17 bash /tmp/_gitlab_service_recovery.sh
set +e
MAX="${1:-3}"
pass=1
while [ "$pass" -le "$MAX" ]; do
  echo "=== gitlab-ctl status (pass $pass/$MAX) ==="
  STAT_OUT=$(gitlab-ctl status 2>&1)
  printf '%s\n' "$STAT_OUT"
  DOWN=$(printf '%s\n' "$STAT_OUT" | sed -n 's/^down:[[:space:]]*\([^:[:space:]]*\):.*/\1/p' | awk '!seen[$0]++')
  if [ -z "$DOWN" ]; then
    echo "All services report as run/up (no 'down:' lines)."
    exit 0
  fi
  echo "--- down services this pass ---"
  printf '%s\n' "$DOWN"
  while IFS= read -r svc; do
    [ -z "$svc" ] && continue
    echo "=== recover: ${svc} ==="
    gitlab-ctl start "$svc" 2>&1
    ec=$?
    if [ "$ec" -ne 0 ]; then
      echo "start failed (${ec}), trying restart..."
      gitlab-ctl restart "$svc" 2>&1
    fi
  done <<EOF
$DOWN
EOF
  pass=$((pass + 1))
done
echo "=== final gitlab-ctl status (after $MAX passes) ==="
gitlab-ctl status 2>&1
exit 12
