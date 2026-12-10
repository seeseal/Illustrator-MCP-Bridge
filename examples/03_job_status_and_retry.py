"""Job IDs: ask a job's status, resend safely, and see a conflicting resend refused.

    python examples/03_job_status_and_retry.py [--mode auto|embedded|attached]

Give a mutation a ``jobId`` you choose. If the call's outcome is unknown (a timeout, a lost
connection), never resend blindly: ask ``job_status`` first. Resending the *same* request under
the same ``jobId`` is deduplicated (it does not run twice); a *different* request under it is
refused. Deduplication lasts while the service runs (records are kept for 15 minutes, up to 500).
"""
import sys
import uuid

from _common import client_from_args, data, run, scratch_document, show

DRAW = "var r = app.activeDocument.pathItems.rectangle(-20, 20, 40, 30); r.name = 'example_job'; 'drawn';"
COUNT = ("var n = 0, p = app.activeDocument.pathItems;"
         "for (var i = 0; i < p.length; i++) if (p[i].name === 'example_job') n++; n;")


async def main():
    async with client_from_args(__doc__) as ai:
        print(f"mode: {ai.mode}")
        async with scratch_document(ai, "example_job_status"):
            job = "example-" + uuid.uuid4().hex[:10]
            request = {"script": DRAW, "return_preview": False, "jobId": job}
            show("first call", await ai.call("illustrator_execute_script", request))

            status = await ai.job_status(job)
            print(f"job status: {(data(status) or {}).get('job', {}).get('status')}")

            show("same request again", await ai.call("illustrator_execute_script", request))
            show("different request, same jobId", await ai.call("illustrator_execute_script",
                                                                {**request, "script": DRAW.replace("40, 30", "80, 30")}))
            counted = await ai.call("illustrator_execute_script",
                                    {"script": COUNT, "read_only": True, "return_preview": False})
            print(f"rectangles drawn: {data(counted)} (one: the resend did not run again)")

            unknown_job = (data(await ai.job_status("example-never-ran")) or {}).get("job") or {}
            print(f"a job the service never saw: status={unknown_job.get('status')}: {unknown_job.get('detail')}")


if __name__ == "__main__":
    sys.exit(run(main))
