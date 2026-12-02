# 0005. Sidecar thread-to-project links with four-level fallback

Store explicit thread-to-project mappings in `thread-projects.json` and resolve projects in this order: thread link, thread title, ancestor link, root title, ignoring links to deleted projects. A sidecar file preserves T3 Code's read-only store and avoids renaming threads, while this precedence lets an explicit root link override the root's title without overriding a delegate whose own title names another project.

Date: 2026-11-07
