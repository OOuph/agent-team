#!/bin/bash
# A stand-in for the race's article engine (`python -m race_pack.articles write-due --day D --max 2`) in the toybox's
# scenario of two game days (the eighth check of 08.12): one match m1 — day N (2026-12-09) writes its preview, day N+1
# (2026-12-10) its review, written over the preview's file (kind=preview → kind=retro), as the real engine does.
# Day N's first run writes the preview and ends with exit 10 (more due: the task stays unmerged — «stuck»); a later run
# finds the preview written and has nothing due (exit 0), as the real engine's status would. Never writes a preview over
# a review.
day="$1"
mkdir -p reviews
state="${TOYBOX_STANDIN_STATE:-/tmp/toybox-standin-state}"; mkdir -p "$state"
runs_of() { local f="$state/engine-$1.count"; local n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 )); echo $n > "$f"; echo $n; }
if [ "$day" = "2026-12-11" ]; then
  # the build's day of the toybox (S33, the second trial run of B, 09.12): three runs of one text each, exit 10, 10, 0 — the
  # runs after the first come on the fast ticks (`team cycle --due` beside a running cycle), not the product's next cycles
  n=$(runs_of "$day")
  printf '<!-- race-review stem=b%s kind=preview day=2026-12-11 engine=stub -->\nThe preview of match b%s (the build).\n' "$n" "$n" > "reviews/b$n.md"
  echo "written: b$n (preview)"
  [ "$n" -lt 3 ] && exit 10
  exit 0
fi
if [ -f reviews/m1.md ] && grep -q 'kind=retro' reviews/m1.md; then
  echo "nothing due for $day: m1 has its review"; exit 0
fi
if [ "$day" = "2026-12-10" ]; then
  printf '<!-- race-review stem=m1 kind=retro day=2026-12-10 engine=stub -->\nThe review of match m1.\n' > reviews/m1.md
  echo "written: m1 (retro)"; exit 0
fi
if [ -f reviews/m1.md ]; then
  # 09.12: day N stays unmerged for its first three runs (exit 10) — a fast tick may follow its first run at once, and day
  # N+1 must still merge the review in between (S31's route)
  n=$(runs_of "$day")
  if [ "$n" -lt 3 ]; then echo "m1 has its preview; more are due (run $((n + 1)))"; exit 10; fi
  echo "nothing due for $day: m1 has its preview"; exit 0
fi
printf '<!-- race-review stem=m1 kind=preview day=2026-12-09 engine=stub -->\nThe preview of match m1.\n' > reviews/m1.md
echo "written: m1 (preview); more are due"
exit 10
