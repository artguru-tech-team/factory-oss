# 0003. Outbox and T3 webhook relay for messaging agents

Deliver dashboard messages and owner answers to agent threads through a local outbox (`relay.json`) consumed by a T3 scheduled webhook task (`t3_thread_send`), rather than writing to T3 Code's database or spawning processes directly. Indirect relay delivery preserves the read-only boundary around T3 Code's SQLite store and supports queueing and retries, trading immediate sub-second delivery for eventual delivery.

Date: 2026-10-29
