# 0008. Tiered infra remediation between unattended fixes and owner approval

Allow infra agents to run stateless remediations (non-stateful service restarts, 7-day journal purges, idle worktree cleanup) unattended, while gating package installs, firewall changes, config edits, and stateful database actions on owner inbox approval with diffs. Splitting execution boundaries avoids alert fatigue and restores stateless services quickly without risking destructive or hard-to-revert host mutations.

Date: 2026-11-25
