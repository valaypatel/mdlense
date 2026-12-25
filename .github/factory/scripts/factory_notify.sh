#!/usr/bin/env bash
# Comments on an issue so the owner gets a notification. The factory posts under the owner's
# account, and GitHub sends no notification for your own activity, so the action runs this as
# github-actions[bot].
#
# Environment: GH_TOKEN, FACTORY_REPO, NUMBER (issue), LABEL (needs-input or review),
# OWNER (who to tag). DRY_RUN=true prints the comment instead of posting it.
set -euo pipefail

: "${FACTORY_REPO:?set FACTORY_REPO to owner/name}"
: "${NUMBER:?set NUMBER to the issue number}"
: "${LABEL:?set LABEL}"
owner="${OWNER:-${FACTORY_REPO%%/*}}"

case "$LABEL" in
  needs-input) message="@$owner the factory has a question above. Reply in a comment to continue." ;;
  review) message="@$owner a pull request is ready for your review (linked above)." ;;
  *)
    echo "factory_notify: nothing to say for label '$LABEL'; doing nothing"
    exit 0
    ;;
esac

if [ "${DRY_RUN:-}" = "true" ]; then
  echo "would comment on #$NUMBER in $FACTORY_REPO: $message"
else
  gh issue comment "$NUMBER" -R "$FACTORY_REPO" --body "$message"
fi
