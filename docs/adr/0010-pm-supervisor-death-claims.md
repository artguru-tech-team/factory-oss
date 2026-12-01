# 0010. Partition dead-thread recovery with PM death claims

Have the supervisor yield threads covered by `pm.death_claims` (threads the PM sent in the last hour or asked to relaunch in the last day), leaving all other dead threads to the supervisor. Because `pm fill` and the supervisor run on independent crons, explicit claim ownership prevents both loops from racing to relaunch the same failed thread in the same minute without merging the two components.

Date: 2026-11-26
