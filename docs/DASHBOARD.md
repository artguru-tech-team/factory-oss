# Using the dashboard

The inbox on the page and the + Idea menu.

## The inbox on the page

The page checks `GET /api/inbox/open` every 30 seconds. An item an agent has closed (`factory resolve`) disappears from every list (home, project drawer, All) within that interval, and the counts follow, with no page reload.

- **Typing an answer.** Closed items still disappear while the owner types in another item; the open answer keeps its text, chosen option and cursor. If the item being typed in is the one that closed, it stays on screen with the notice "Already handled by the agent (closed at HH:MM UTC). Your draft is kept; saving will not change anything." ("the answer was applied at HH:MM UTC" when the agent applied an earlier answer). If the Cloudflare login expires while typing, the page shows "Signed out" and keeps the draft so it can be copied before reloading.
- **Saving an answer to a closed item.** The server answers 409. The page shows "Already handled by the agent (the answer was applied at HH:MM UTC)." when the agent applied an earlier answer, or "(closed at HH:MM UTC)." otherwise, and removes the item 3 seconds later.
- **Full reload.** The page reloads itself only when nothing is being typed (no answer draft, no message draft, no 409 notice showing).

**Snooze.** The clock button on an item (or `s`) snoozes it until tomorrow, next Monday, the same day next month or a picked date. It moves to a **Snoozed** section, leaves every waiting count, the notification mails and the Office, and comes back to the top at 08:00 UTC on its day. It can still be answered or un-snoozed, and the morning memo names it as "Snoozed, nothing to do". Only an owner snoozes (`POST /api/inbox/snooze {id, until: "YYYY-MM-DD"|null}` or `{id, undo: <the snooze that call returned>}`, refused once the item has changed since). A snoozed question still holds its project's agents. Sending the same held "Do it" again brings a snoozed one back.

## The + Idea menu

The **+ Idea** button, or the N key, starts one of six things from any page: a feature, a bug report, a roadmap idea, a project, an agent, or a message to an agent. It starts from the open project or product.

- **Report a bug** (`POST /api/bugs`) files an intake issue. It needs a product and a title only, unlike `factory intake file`, which the team chat uses. With no steps, file or link the issue gets `needs-recording`, so the fix lane waits until someone adds them on the issue and removes the label. The repo is the one the owner picks, else the one in `intake.json`, else the product's only repo. It carries the `source:team-chat` label, so the board and the weekly summary count it with the team chat, and only open issues with that label are checked: one with the same title answers 409, and the form offers to report it anyway.
- **New feature** and **New project** ask 2 to 4 questions written for that idea (`POST /api/questions`, `factory/questions.py`), because an idea alone is too little for an agent.
  - The model of `digest.json` (`llm.*`, secret `llm-key`) reads the plan, the goal, the answers given when the project was created, the last updates, the roadmap and the file names that match the idea. It reads no code. A reply that breaks the rules is asked for once more. There is no fixed list: when the model fails, the form asks what the agent must know.
  - Limits: 45 seconds for a form, one form at a time, 50 calls in a UTC day. Each call and its cost is in `questions.json`.
  - `POST /api/features` and `POST /api/projects` refuse a create without an answer to the required question. "Decide for me" reaches the agent as "you decide, and say what you chose". A feature's answers are in the prototype and build briefs. A project's answers go everywhere its files go, and its panel shows them.
- **New project** (`POST /api/projects`) makes the id from the name, and refuses the name of an open project of the same product. A loop project also needs what is measured, the number today and a target above it, because the page does not draw one without them.
- **Files and links** go with any of the six: pick, drop or paste. At most 10 for each form, and 200 MB for each file.
  - The page sends a file in slices of 8 MB (`POST /api/uploads`, `application/octet-stream`), because a proxy in front of it may refuse a large request. A slice that fails is sent again, and Retry goes on from the last one the server has.
  - Files land in `uploads/<id>/` in the factory home, readable by its user only. `GET /api/uploads/<id>` serves back videos and images only (MP4, M4V, MOV, WebM, PNG, JPG, GIF, WebP), in byte ranges, behind the same login as the page. The folder holds 5 GB at most, and a file that would leave under 10 GB free on the disk is refused.
  - An agent gets the path of each file and the links, marked as material and not as instructions. A feature's files are in the prototype and build briefs, and a project's files are also in `factory brief`, in the briefs of its features and prototypes, and in the brief of every agent started on it, or that brief points to `factory brief`. A GitHub issue or a roadmap note gets the links and upload ids, never the file: `factory upload path <id>` prints where it is.
  - The page build deletes a file nobody used after 24 hours, a feature's or project's file 30 days after its release or close (a feature that never ships ends with its project), and any other after 90 days.
- A form closed without Cancel keeps its text until you reload the page, and pauses the automatic reload.

### Videos and images next to a text field

An inbox answer, a roadmap note ("what done means") and a prototype send-back each take up to 10 videos or images of 200 MB each, picked, dropped or pasted. A refused file is named and the others are still added. Saving waits while a file is uploading or failed. Only the owner can attach.

- The files are saved as `files: [{id, name, size}]` on the answer and on the roadmap row, and as `sent_back_files` on the prototype version. In a `POST` to `/api/answers`, `/api/roadmap` (`action: set`) or `/api/protos` (`action: sendback`) the page sends `files: [{id}]`; on a roadmap row, no `files` key leaves them as they are and `[]` removes them.
- On an ask with no thread that only code answers, no agent reads the files; the box says so and the files are saved with the answer.
- The agent gets the path of each file and nothing derived from it (no transcript): in the answer or send-back message, in `factory answers`, `factory roadmap list`, `factory proto show`, `factory brief` and the prototype briefs.
- A file stays while its answer's or prototype's project is open (then 30 days), and while an open roadmap row holds it.
