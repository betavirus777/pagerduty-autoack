#!/usr/bin/env python3
"""PagerDuty auto-ack, cloud version.

Every run:
  1. If the user is on-call, ack every TRIGGERED incident assigned to them on SERVICE_ID.
  2. Report every open incident (triggered or acknowledged) that has been active > 30 min.
Writes a CSV log of acks and prints a plain-text summary at the end.
"""
import csv
import json
import os
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import requests

PD_TOKEN = os.getenv("PAGERDUTY_API_KEY") or os.getenv("PAGERDUTY_TOKEN")
SERVICE_ID = os.getenv("PD_SERVICE_ID", "")   # service to auto-ack for
ASSIGNEE_ID = ""                               # filled from the API key's own user (/users/me)
# PD_QUIET=1 prints counts only (for public run logs): no titles, links or IDs.
QUIET = os.getenv("PD_QUIET") == "1"
LONG_RUNNING = timedelta(minutes=30)

DATA_DIR = pathlib.Path(os.getenv("PD_DATA_DIR", "/mnt/project-files/pagerduty"))
ACK_LOG = DATA_DIR / "acked_incidents.csv"
STATE_FILE = DATA_DIR / "state.json"
API = "https://api.pagerduty.com"


def headers(extra=None):
    h = {"Authorization": f"Token token={PD_TOKEN}",
         "Accept": "application/vnd.pagerduty+json;version=2"}
    h.update(extra or {})
    return h


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def get_all(path, key, params):
    out, offset = [], 0
    while True:
        r = requests.get(f"{API}/{path}", headers=headers(),
                         params={**params, "limit": 100, "offset": offset}, timeout=20)
        r.raise_for_status()
        body = r.json()
        out += body.get(key, [])
        if not body.get("more"):
            return out
        offset += 100


def is_on_call(now):
    for oc in get_all("oncalls", "oncalls", {"user_ids[]": ASSIGNEE_ID, "time_zone": "UTC"}):
        start = parse(oc["start"]) if oc.get("start") else None   # null = permanent on-call
        end = parse(oc["end"]) if oc.get("end") else None
        if (start is None or start <= now) and (end is None or now <= end):
            return True, (oc.get("schedule") or {}).get("summary") or oc["escalation_policy"]["summary"]
    return False, None


def me():
    r = requests.get(f"{API}/users/me", headers=headers(), timeout=20)
    r.raise_for_status()
    u = r.json()["user"]
    return u["id"], u["email"]


def ack(incident_id, email):
    r = requests.put(f"{API}/incidents/{incident_id}",
                     headers=headers({"Content-Type": "application/json", "From": email}),
                     json={"incident": {"type": "incident_reference", "status": "acknowledged"}},
                     timeout=20)
    r.raise_for_status()


def log_ack(inc):
    new = not ACK_LOG.exists()
    with ACK_LOG.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["acked_at_utc", "incident_id", "number", "title", "created_at", "html_url"])
        w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), inc["id"],
                    inc.get("incident_number"), inc.get("title") or inc.get("summary"),
                    inc.get("created_at"), inc.get("html_url")])


def fmt_age(td):
    m = int(td.total_seconds() // 60)
    return f"{m // 1440}d {m % 1440 // 60}h {m % 60}m" if m >= 1440 else f"{m // 60}h {m % 60}m"


def main():
    global ASSIGNEE_ID
    now = datetime.now(timezone.utc)
    if not PD_TOKEN:
        print("ERROR: PAGERDUTY_API_KEY is not set")
        return 2
    if not SERVICE_ID:
        print("ERROR: PD_SERVICE_ID is not set")
        return 2
    ASSIGNEE_ID, email = me()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"reported_long": []}

    lines = [f"PagerDuty auto-ack run at {now:%Y-%m-%d %H:%M} UTC"]
    on_call, sched = is_on_call(now)
    acked, failed = [], []
    if on_call:
        lines.append("On-call: yes" + ("" if QUIET else f" ({sched})"))
        triggered = get_all("incidents", "incidents", {
            "statuses[]": "triggered", "user_ids[]": ASSIGNEE_ID, "service_ids[]": SERVICE_ID})
        if triggered:
            for inc in triggered:
                try:
                    ack(inc["id"], email)
                    log_ack(inc)
                    acked.append(inc)
                except Exception as e:
                    failed.append((inc, str(e)))
    else:
        lines.append("On-call: no, so nothing was acked")

    lines.append(f"Acked this run: {len(acked)}")
    for inc in ([] if QUIET else acked):
        lines.append(f"  #{inc.get('incident_number')} {inc.get('title')}  {inc.get('html_url')}")
    if QUIET and failed:
        lines.append(f"  FAILED to ack {len(failed)} incident(s)")
    for inc, err in ([] if QUIET else failed):
        lines.append(f"  FAILED to ack #{inc.get('incident_number')} {inc.get('title')}: {err}")

    open_incs = get_all("incidents", "incidents", {
        "statuses[]": ["triggered", "acknowledged"], "service_ids[]": SERVICE_ID})
    long_running = sorted([i for i in open_incs if now - parse(i["created_at"]) > LONG_RUNNING],
                          key=lambda i: i["created_at"])
    newly_long = [i for i in long_running if i["id"] not in state["reported_long"]]
    lines.append(f"Open incidents on service: {len(open_incs)}; active > 30 min: {len(long_running)}"
                 f" ({len(newly_long)} new since last run)")
    for i in ([] if QUIET else long_running):
        tag = "NEW " if i in newly_long else ""
        lines.append(f"  {tag}#{i.get('incident_number')} [{i['status']}] {fmt_age(now - parse(i['created_at']))}"
                     f"  {i.get('title')}  {i.get('html_url')}")

    state["reported_long"] = [i["id"] for i in long_running]
    state["last_run"] = now.isoformat(timespec="seconds")
    STATE_FILE.write_text(json.dumps(state, indent=1))

    noteworthy = bool(acked or failed or newly_long)
    lines.append(f"NOTEWORTHY: {'yes' if noteworthy else 'no'}")
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        # Request errors include URLs with IDs, so keep them out of public logs.
        print(f"ERROR: {type(e).__name__}" + ("" if QUIET else f": {e}"))
        sys.exit(1)
