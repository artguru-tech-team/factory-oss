# 0004. Launch new agents through a dispatcher thread

Never launch new agent threads directly from the dashboard server; instead, route new-agent requests through a configured live dispatcher thread (`assign.dispatcher`), returning 409 when it is unavailable. Delegating launches lets an agent choose a quota-eligible account, create the worktree thread, and register it via `factory agent assign`, avoiding duplicating orchestration logic or thread-creation privileges in the web server.

Date: 2026-11-07
