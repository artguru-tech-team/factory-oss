# 0001. T3 Code as control panel and read-only agent registry

Use T3 Code as the control panel and read-only agent registry via its local SQLite database rather than forking Mission Control or running a separate orchestrator. Reading T3 Code's state avoids building and maintaining another agent runner while keeping session, subagent, and request visibility in one place, at the cost of coupling telemetry to T3 Code's schema and external control surface.

Date: 2026-10-28
