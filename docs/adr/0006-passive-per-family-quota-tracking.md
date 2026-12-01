# 0006. Passive per-family quota tracking without probing

Compute quota per account and model family from existing host readings, reactive run-limit marks, and manual entries without sending active probe requests, letting a run mark with a reset timestamp override even newer host readings until that reset. Avoiding probes spends zero quota and works for plans without readings, while reactive reset marks prevent stale or missing host numbers from routing new work into an exhausted model family.

Date: 2026-11-18
