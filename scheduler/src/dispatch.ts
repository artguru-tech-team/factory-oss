// Calls the host's signed dispatch route (factory/dispatch.py) for one job and follows it to its end.
// Free of the trigger.dev SDK, so the repo's tests run it against the real route.
import { createHmac, randomUUID } from "node:crypto";

/** A failure that another attempt cannot fix: the task must not retry it. */
export class Permanent extends Error {}

export type Outcome = { status: "done" } | { status: "skipped"; why: string };

const ON_CRON = "job is still on cron"; // dispatch.ON_CRON on the host

export function sign(key: string, timestamp: string, body: string): string {
  return "v1=" + createHmac("sha256", key).update(`${timestamp}.${body}`).digest("hex");
}

/**
 * One run of one job. A retry sends the same `run` id: the host attaches it to the process it already
 * started, or answers 410 if it restarted since, and never runs the job a second time for that id.
 * A thrown plain Error is worth a retry (the host did not answer); a Permanent one is not, so a job
 * that ran and failed is never run again here: it fails the run, which raises the alert.
 */
export async function runJob(options: {
  url: string;
  key: string;
  job: string;
  run: string;
  wait: (seconds: number) => Promise<unknown>;
  maxPolls?: number; // 200 polls, a minute apart at most, is a little over three hours
}): Promise<Outcome> {
  const { url, key, job, run, wait, maxPolls = 200 } = options;
  for (let polls = 0; polls <= maxPolls; polls++) {
    const body = JSON.stringify({ job, run, poll: polls > 0, nonce: randomUUID() });
    const timestamp = String(Math.floor(Date.now() / 1000));
    const response = await fetch(url.replace(/\/+$/, "") + "/dispatch", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "User-Agent": "factory-scheduler",
        "X-Factory-Timestamp": timestamp,
        "X-Factory-Signature": sign(key, timestamp, body),
      },
      body,
      redirect: "error", // a signed request never follows a redirect
      signal: AbortSignal.timeout(30_000),
    });
    const answer = (await response.json().catch(() => ({}))) as { done?: boolean; exit?: number; error?: string };
    const { status } = response;
    if (status === 200 && answer.done === true) {
      if (answer.exit === 0) return { status: "done" };
      throw new Permanent(`job ${job} exited ${answer.exit}; its log is on the host`);
    }
    if (status === 202) {
      // waits over 5 seconds are checkpointed, so they cost nothing
      await wait(Math.min(10 * 2 ** polls, 60));
      continue;
    }
    // as under cron: the next tick tries again; the host counts a job that is stuck as failing
    if (status === 423) return { status: "skipped", why: "already running" };
    if (status === 403 && answer.error === ON_CRON) return { status: "skipped", why: ON_CRON };
    const message = `dispatch of ${job} answered ${status}${answer.error ? `: ${answer.error}` : ""}`;
    if (status >= 500 || status === 429) throw new Error(message);
    throw new Permanent(message);
  }
  throw new Permanent(`job ${job} was still running after ${maxPolls} polls`);
}
