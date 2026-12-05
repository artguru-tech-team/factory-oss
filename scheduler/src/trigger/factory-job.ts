// The one task. `factory dispatch move <job>` on the host creates a schedule for it, with the job id
// as the schedule's externalId and the job's own cron line as its timing; `factory dispatch back`
// deletes that schedule. Only the factory's own jobs can be named: the host refuses any other.
import { AbortTaskRunError, schedules, wait } from "@trigger.dev/sdk";
import { Permanent, runJob } from "../dispatch.ts";

export const factoryJob = schedules.task({
  id: "factory-job", // dispatch.TASK on the host
  machine: "micro", // it only signs a request and waits
  // retries cover a host that did not answer, never a job that ran and failed
  retry: { maxAttempts: 4, factor: 2, minTimeoutInMs: 15_000, maxTimeoutInMs: 120_000 },
  run: async (payload, { ctx }) => {
    const { FACTORY_DISPATCH_URL: url, FACTORY_DISPATCH_KEY: key } = process.env;
    const job = payload.externalId;
    if (!url || !key || !job) {
      throw new AbortTaskRunError("set FACTORY_DISPATCH_URL and FACTORY_DISPATCH_KEY, and run from a schedule");
    }
    try {
      return await runJob({ url, key, job, run: ctx.run.id, wait: (seconds) => wait.for({ seconds }) });
    } catch (error) {
      if (error instanceof Permanent) throw new AbortTaskRunError(error.message);
      throw error;
    }
  },
});
