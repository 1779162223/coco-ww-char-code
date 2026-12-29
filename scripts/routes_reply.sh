#!/usr/bin/env bash
# 按结果(STATE, 见 routes.py)回复投稿。开着的投稿就是等着审核的, 别的都关上。
set -euo pipefail

# 以前那些等待审核的回复: 方框去掉, 免得点到旧的
retire() {
  gh api --paginate "repos/$GITHUB_REPOSITORY/issues/$NUMBER/comments" \
    --jq '.[] | select(.user.login == "github-actions[bot]" and (.body | contains("<!-- coco-route "))) | .id' |
    while read -r id; do
      gh api --silent -X PATCH "repos/$GITHUB_REPOSITORY/issues/comments/$id" -f body="$1"
    done
}
reply() { gh issue comment "$NUMBER" -R "$GITHUB_REPOSITORY" --body-file "$RUNNER_TEMP/reply.md"; }
finish() { gh issue close "$NUMBER" -R "$GITHUB_REPOSITORY" --reason "$1"; }

case "$STATE" in
  pending)
    retire '投稿改过了, 看下面最新的回复。'
    reply
    gh issue reopen "$NUMBER" -R "$GITHUB_REPOSITORY"
    ;;
  refused)
    retire '投稿改过了, 看下面最新的回复。'
    reply
    finish 'not planned'
    ;;
  same)
    retire '投稿改过了, 看下面最新的回复。'
    reply
    finish completed
    ;;
  accepted)
    retire '这一版审核通过了。'
    reply
    finish completed
    ;;
  rejected)  # 方框留着, 点错了还能改点通过
    reply
    finish 'not planned'
    ;;
  stale) reply ;;
esac
