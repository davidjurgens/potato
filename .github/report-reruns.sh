#!/usr/bin/env bash
# List the tests that failed and then passed on a retry (pytest-rerunfailures
# with -rR), in the job summary and as warning annotations. Never fails the
# job: the pytest step already decided that.
log="${1:-pytest-output.txt}"
[ -f "$log" ] || exit 0

# Short-summary lines look like "RERUN <nodeid>", "FAILED <nodeid> - <msg>"
# and "ERROR <nodeid> - <msg>". A node id can contain spaces
# (test_x[a b]), so take everything after the first word and cut at " - ".
ids() {
  grep -E "^$1 " "$log" | sed -E "s/^$1 //; s/ - .*$//" | sort -u
}
reruns=$(ids RERUN)
[ -z "$reruns" ] && exit 0
failed=$(printf '%s\n%s\n' "$(ids FAILED)" "$(ids ERROR)" | sed '/^$/d' | sort -u)

flaky=$(comm -23 <(echo "$reruns") <(echo "$failed"))
failed_every_attempt=$(comm -12 <(echo "$reruns") <(echo "$failed"))

{
  if [ -n "$flaky" ]; then
    echo "### Tests that passed on a retry"
    echo
    echo "Each of these failed at least once in this job and then passed, so it is flaky and needs a fix."
    echo
    echo "$flaky" | sed 's/^/- `/; s/$/`/'
    echo
  fi
  if [ -n "$failed_every_attempt" ]; then
    echo "### Tests that failed every attempt"
    echo
    echo "$failed_every_attempt" | sed 's/^/- `/; s/$/`/'
  fi
} >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
while IFS= read -r t; do
  [ -n "$t" ] && echo "::warning title=Flaky test (passed on retry)::$t"
done <<< "$flaky"
exit 0
