#!/usr/bin/env bash
# 主人点了通过(EVENT=issue_comment)就收进 routes/, 别的时候只重新生成索引; 有变化就提交推送。推的时候别人先推了就拿最新的重来。
set -euo pipefail

git config user.name 'github-actions[bot]'
git config user.email 'github-actions[bot]@users.noreply.github.com'

for attempt in 1 2 3 4 5; do
  if [ "${EVENT:-}" = issue_comment ]; then
    python3 -I scripts/routes.py review "$RUNNER_TEMP/known" "$GITHUB_EVENT_PATH" "$RUNNER_TEMP/reply.md"
    message="feat: 收录刷声骸路线 (#$NUMBER)"
  else
    python3 -I scripts/routes.py build "$RUNNER_TEMP/known"
    message='chore: 重新生成路线索引'
  fi
  git add -A routes routes.json
  if git diff --staged --quiet; then
    exit 0
  fi
  git commit -q -m "$message"
  if git push -q origin HEAD:main; then
    exit 0
  fi
  git fetch -q origin main
  git reset -q --hard origin/main
  sleep "${RETRY_WAIT:-$((attempt * 3))}"
done
echo '一直推不上去' >&2
exit 1
