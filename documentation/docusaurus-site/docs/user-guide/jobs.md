# Jobs

The **Jobs** page lists the long-running operations you started, such as an archive build, with the status of each. It is available in every deployment. A deployment that has no job kind registered shows an empty list.

Open **Jobs** from the profile menu in the top bar (the same menu as **API Key Management**), or go to `#/jobs`. The link appears when your role allows listing jobs.

## The Jobs page

The table lists your own jobs across all assets, newest first, with the time created, the kind and job ID, the asset, the status and how long the record is kept.

-   **Search** finds a job by job ID, asset ID, kind name or status among the jobs loaded. **Load more** adds older jobs, which the search then covers.
-   **Filter jobs by kind** and **Filter jobs by status** ask the service for the matching jobs. The kind list comes from the kinds your role may use.
-   **Filter jobs by scope** narrows the jobs loaded to those on an asset, on a database as a whole, or at deployment level. It works on the rows already loaded, like the search. The **Scope** column names each job's level and links to the database's jobs.
-   The refresh button beside the search reloads the list.
-   A job that is queued or running is checked again every 5 seconds while the page is in view. When a job changes status, a screen reader announces it (for example "Zip Archive job AB12CD is now Succeeded.").
-   Select a job's kind to open its detail page.

## Cancel a job

A cancel control appears on a job only when the service says you may cancel it: the job is yours, it is still open and its kind can be cancelled. It asks you to confirm.

-   A job that ends before the cancel arrives is left as it ended, and the dialog says so.
-   Some kinds stop at once; others show **Cancel requested** until the job confirms the end.
-   If the cancel is refused because the job already ended or cannot be cancelled, the page says so and the job is unchanged.

Your role's permissions decide whether the control is enabled. A control that your role does not allow is greyed with the reason.

## Job details

The detail page (`#/jobs/<job ID>`) shows the status, the reason code for a capped or failed job, the times, the asset, the parameters the job was started with (labelled from the kind's parameter schema), its progress and the number of outputs. Structured values show as readable text with the raw JSON behind a **Raw JSON** expander. It follows an open job until it ends. A job that does not exist, has expired or belongs to someone else reads as **Job not found**, and the page does not tell which.

## Jobs on an asset

The asset page has a **Jobs** tab that lists your jobs for that asset with the same search, filters and cancel. Where your role allows it, **Show all users** lists every user's jobs for the asset that you may read. Those rows show who started each job, and you can cancel only your own.

## Jobs on a database

A job can belong to a database as a whole instead of to one asset (a query over a database, for example). The **Scope** column links each such job to its database's Jobs page (`#/databases/<database>/jobs`, reached from those links and from a job's detail page). That page lists your database-level jobs, not the jobs of the database's assets, which are on each asset's **Jobs** tab. **Show all users** appears there too where your role allows it.

## Download a job's output

When a job lists outputs, the detail page shows each with a **Download** button. The button asks the service for a short-lived link and opens it; the service checks your access again at that moment, so a download can be refused later even when the output is listed. A refusal is shown on the page and announced to screen readers. The button is greyed when your role does not allow output downloads. Another user's job lists its outputs only where its kind allows that. On the Jobs list and the asset's Jobs tab, a succeeded job with exactly one output has the same **Download** button in its Actions column, and a job with several outputs has a **View outputs** link to the detail page.

## How long jobs are kept

Each job record is kept for a number of days after it ends (7 by default, set per kind) and is then removed. The **Kept until** column shows when. The files a job produced follow the rules of the kind that made them.

See the [Jobs API](../api/jobs.md) for the service contract. Download as Zip jobs are also listed in the [Download Queue](zip-downloads.md).
