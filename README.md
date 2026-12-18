# pagerduty-autoack

GitHub Actions runs `autoack.py` every 5 minutes. If the API key's user is on-call, it
acknowledges their triggered incidents on one service and counts incidents open longer
than 30 minutes. Run logs show counts only (`PD_QUIET=1`).

Repository secrets: `PAGERDUTY_API_KEY`, `PD_SERVICE_ID`.

`keepalive.yml` re-enables the schedule monthly, since GitHub pauses scheduled workflows
in repos with no activity for 60 days.
