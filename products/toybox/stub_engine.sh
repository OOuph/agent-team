#!/bin/bash
# A stand-in for the race's article engine (`python -m race_pack.articles write-due --day D --max 2`) in the toybox's
# scenario of two game days (the eighth check of 08.12): one match m1 — day N (2026-12-09) writes its preview, day N+1
# (2026-12-10) its review, written over the preview's file (kind=preview → kind=retro), as the real engine does.
# Day N's first run writes the preview and ends with exit 10 (more due: the task stays unmerged — «stuck»); a later run
# finds the preview written and has nothing due (exit 0), as the real engine's status would. Never writes a preview over
# a review.
day="$1"
mkdir -p reviews
if [ "$day" = "2026-12-11" ]; then
  # the build's day of the toybox (S33, the second trial run of B, 09.12): its writer task writes the text b1; a day after
  # S31's and S32's, so the order of the days holds the build's task behind theirs and their route stays as it was
  if [ -f reviews/b1.md ]; then echo "nothing due for $day: b1 is written"; exit 0; fi
  printf '<!-- race-review stem=b1 kind=preview day=2026-12-11 engine=stub -->\nThe preview of match b1 (the build).\n' > reviews/b1.md
  echo "written: b1 (preview)"; exit 0
fi
if [ -f reviews/m1.md ] && grep -q 'kind=retro' reviews/m1.md; then
  echo "nothing due for $day: m1 has its review"; exit 0
fi
if [ "$day" = "2026-12-10" ]; then
  printf '<!-- race-review stem=m1 kind=retro day=2026-12-10 engine=stub -->\nThe review of match m1.\n' > reviews/m1.md
  echo "written: m1 (retro)"; exit 0
fi
if [ -f reviews/m1.md ]; then
  echo "nothing due for $day: m1 has its preview"; exit 0
fi
printf '<!-- race-review stem=m1 kind=preview day=2026-12-09 engine=stub -->\nThe preview of match m1.\n' > reviews/m1.md
echo "written: m1 (preview); more are due"
exit 10
