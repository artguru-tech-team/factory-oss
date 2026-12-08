// The factory's own trigger.dev project. TRIGGER_PROJECT_REF is the project's ref (proj_...),
// given at deploy time so no instance value lives in this repo.
import { defineConfig } from "@trigger.dev/sdk";

export default defineConfig({
  project: process.env.TRIGGER_PROJECT_REF ?? "",
  dirs: ["./src/trigger"],
  maxDuration: 600, // seconds of compute; the waits between polls do not count
});
