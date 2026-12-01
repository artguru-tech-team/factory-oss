# 0009. Route PM relaunch quota marks through the dispatcher

When `pm fill` detects a PM-launched thread failed on a limit error with no reset time, instruct the dispatcher thread to run `factory quota mark` for the account it picked before relaunching on the next route. Because T3 Code's database records no account IDs, routing the mark through the dispatcher avoids building and syncing a separate account-to-thread registry inside the factory engine.

Date: 2026-11-26
