# 0007. Cron state-diffing for PR event wakeups

Detect autopilot PR events (CI completion, merges, change requests) by polling linked PRs in the 30-minute `factory autopilot run` cron and diffing against saved project state so unchanged states never re-trigger. Polling reuses existing CLI access and avoids exposing an inbound webhook endpoint or managing per-repo webhook secrets, trading instant notifications for up to 30 minutes of latency.

Date: 2026-11-19
