// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

/**
 * All in-app help copy: the ⓘ tooltips and the Help page. Written for Power BI developers, so Snowflake terms are
 * explained in passing. Inline text may use `code` and [links](#section-id); the Help page renders both, tooltips
 * render `code` only.
 */

export interface Tip {
  text: string;
  /** A Help section id; the tooltip ends with "Learn more" linking to /help#more. */
  more?: string;
}

export type HelpBlock =
  | { p: string }
  | { list: string[]; ordered?: boolean }
  | { terms: [string, string][] }
  | { callout: string; tone?: "warn" | "info" }
  | { glossary: "statuses" | "storage" | "terms" };

export interface HelpSection {
  id: string;
  title: string;
  group: HelpGroup;
  body: HelpBlock[];
}

export const HELP_GROUPS = ["Getting started", "Sync", "Reference", "Troubleshooting"] as const;
export type HelpGroup = (typeof HELP_GROUPS)[number];

/** What every job, run and review status means. Each key in `lib/syncView.ts` tones has an entry. */
export const STATUS_GLOSSARY = {
  ACTIVE: "The job is scheduled and runs on its own.",
  OK: "The run finished and applied everything the policy allows.",
  NOOP: "The run found nothing to do: both sides already match the last sync.",
  APPLIED: "The change was written to its target.",
  APPROVED: "Someone approved the review item; it is applied on approval or on the next run.",
  ADOPT: "A baseline was taken: both sides as they were became the new starting point.",
  PAUSED: "The job's schedule is on hold. Nothing runs until someone resumes it.",
  SKIPPED: "The run stopped without changing anything, because sync is paused or another run holds the job's lock.",
  RETRY: "The last run failed but will be retried on schedule. After 3 failures in a row the job becomes Failed.",
  BLOCKED: "The Power BI model's definition could not be read (PBIGEN150), so runs stop until the model is fixed.",
  NEEDS_ADOPTION: "The job has no baseline yet. Use Adopt baseline before it can sync anything.",
  OPEN: "The review item is waiting for someone to approve or reject it.",
  FAILED: "Runs keep failing, for example a refused Fabric secret. Fix the cause, then resume the job.",
  ORPHANED: "The semantic view or the Power BI model no longer exists. Nothing is recreated; resume once it is back.",
  REJECTED: "Someone rejected the review item; neither side is changed.",
  ERROR: "Something went wrong in this step; see the run or audit detail.",
} as const;

export type StatusName = keyof typeof STATUS_GLOSSARY;

export const STORAGE_GLOSSARY: [string, string][] = [
  ["Import", "Power BI copies the data into the model on each refresh. Fastest to query; only as fresh as the last refresh."],
  ["DirectQuery", "Every visual sends a live query to Snowflake. Always current, and uses warehouse time for each query."],
  ["Dual", "The table can act as Import or DirectQuery, whichever the query needs. Use it for dimension tables shared by both."],
  ["Composite", "A preset that mixes modes: large fact tables in DirectQuery, dimension tables in Dual."],
];

export const TERM_GLOSSARY: [string, string][] = [
  ["Semantic view", "A Snowflake object that defines tables, relationships, dimensions and metrics in one place. It is the source this app reads."],
  ["Semantic model", "The Power BI dataset: tables, relationships, measures. The app generates one from a semantic view."],
  ["PBIP", "A Power BI project: a folder of text files (TMDL and JSON) that Power BI Desktop opens like a .pbix."],
  ["TMDL", "Tabular Model Definition Language, the text format a PBIP uses for the model."],
  ["Workspace", "A Fabric (Power BI service) workspace. It needs Fabric or Premium capacity to publish through the API."],
  ["Warehouse", "Snowflake compute. Queries and scheduled jobs need one; it costs credits only while it runs."],
  ["Task", "A Snowflake scheduled job. Each sync job is a task that calls the sync procedure on its schedule."],
  ["Cron", "A schedule written as five fields (minute, hour, day, month, weekday), like `7 * * * *` for 7 minutes past every hour."],
  ["Baseline (BASE)", "The snapshot of both sides taken at the last successful sync. Changes are measured from it."],
  ["Service principal", "An app identity in Entra ID. Publishing and sync use it so no person has to stay signed in."],
  ["Role", "A Snowflake set of privileges. The app's roles are `PBIPGEN_SYNC_VIEWER` and `PBIPGEN_SYNC_ADMIN`."],
];

const BASE_TIPS = {
  // Sync job form: source and target
  "sync.view": {
    text: "The Snowflake semantic view to keep in step with Power BI. You need at least SELECT on it. Each view can have many jobs, but only one writer.",
    more: "how-sync-works",
  },
  "sync.jobId": {
    text: "A short name for the job, used in the URL, the audit log and the name of its Snowflake task. Because it names the task, it can't be changed later.",
  },
  "sync.url": {
    text: "Paste a semantic model link from the Power BI service, such as app.powerbi.com/groups/<workspace>/datasets/<model>. The two ids are read from it.",
  },
  "sync.workspace": {
    text: "The Fabric workspace that holds the Power BI semantic model. The app's service principal must be a member with at least Contributor access.",
    more: "publish-errors",
  },
  "sync.model": {
    text: "The Power BI semantic model this job syncs with. It is usually one you published from this app, but any model built on the same view works.",
    more: "how-sync-works",
  },
  "sync.warehouse": {
    text: "The Snowflake warehouse the job's task runs on. Runs are short (a few minutes for a Fabric write), so an X-Small warehouse is usually enough.",
    more: "schedules",
  },
  "sync.writer": {
    text: "A writer job may also change the semantic view when Power BI changes, such as a new description or measure. Only one job per view can be the writer; all other jobs are read-only.",
    more: "writer-vs-read-only",
  },
  "sync.check": {
    text: "Checks the form without saving: required fields are filled in, the view and model are ones you can see, and the policy is valid.",
  },
  "sync.previewAfterSave": {
    text: "After saving, run a preview that shows what the first run would change. Nothing is written by a preview.",
    more: "preview-and-run",
  },

  // Schedule picker
  "sync.schedule.frequency": {
    text: "How often the job's Snowflake task runs. Each run compares both sides and applies what the policy allows; a run with nothing to do costs very little.",
    more: "schedules",
  },
  "sync.schedule.every": {
    text: "How many hours between runs. Jobs can run at most every 15 minutes; use a task schedule for anything finer than hourly.",
    more: "schedules",
  },
  "sync.schedule.minute": {
    text: "The minute past the hour to run at. An off-peak minute like :07 avoids many jobs starting at the same instant.",
  },
  "sync.schedule.time": {
    text: "The time of day to run, in the time zone below.",
  },
  "sync.schedule.days": {
    text: "The weekdays to run on. Pick at least one.",
  },
  "sync.schedule.cron": {
    text: "A Snowflake task schedule in cron form: `USING CRON <minute> <hour> <day> <month> <weekday> <time zone>`. It can't run more often than every 15 minutes.",
    more: "schedules",
  },
  "sync.schedule.tz": {
    text: "The time zone the schedule is read in. Snowflake handles daylight-saving changes for named zones such as Europe/London.",
  },
  "sync.schedule.next": {
    text: "The next few run times worked out from the schedule. Paused jobs don't run until resumed.",
  },

  // Policy
  "policy.auto_apply_pbi": {
    text: "Apply Snowflake changes to Power BI on each run without asking. Turn this off to send every change to the review queue instead.",
    more: "sync-policy",
  },
  "policy.auto_apply_sv": {
    text: "Writer jobs only. Apply Power BI changes to the semantic view without asking. Off by default, so Power BI changes wait for an admin's approval.",
    more: "sync-policy",
  },
  "policy.refresh_after_write": {
    text: "Refresh the Power BI model after a run writes to it, so Import tables pick up the new definition straight away. Refreshing uses Fabric capacity and warehouse time.",
    more: "sync-policy",
  },
  "policy.non_writer_drift": {
    text: "What a read-only job does when someone edits the model in Power BI. Revert: put the Snowflake version back. Keep: leave the edit alone. Hold: send it to review.",
    more: "writer-vs-read-only",
  },
  "policy.max_measures_per_run": {
    text: "The most Power BI measures one run translates for Snowflake. It keeps a big change from turning into one huge run; any beyond the cap are left for review.",
    more: "sync-policy",
  },
  "policy.rel_tol": {
    text: "Before a Power BI measure is written back as a Snowflake metric, both are queried and must agree within this relative tolerance. 1e-6 allows rounding noise, nothing more.",
    more: "sync-policy",
  },

  // Owners
  owners: {
    text: "When something changed on only one side, the job copies it over. When both sides changed the same thing, this table decides: Snowflake wins, Power BI wins, or a person decides in the review queue.",
    more: "who-wins",
  },
  "owner.exists": {
    text: "Adding or deleting a table, column or measure. Defaults to Ask a person, because a delete can break reports.",
    more: "who-wins",
  },
  "owner.name": {
    text: "Renaming an object. Defaults to Ask a person, because report visuals refer to objects by name.",
    more: "who-wins",
  },
  "owner.expression": {
    text: "The calculation: the SQL behind a metric or the DAX of a measure. Defaults to Snowflake, so the governed definition stays the source of truth.",
    more: "who-wins",
  },
  "owner.description": {
    text: "The description shown in the Power BI field list and in Snowflake. Defaults to Ask a person.",
    more: "who-wins",
  },
  "owner.format_string": {
    text: "How a number or date is displayed, like `#,0.00` or `0%`. Defaults to Power BI, where formats are usually tuned.",
    more: "who-wins",
  },
  "owner.display_folder": {
    text: "The folder a field appears in on the Power BI Data pane. Power BI-only, so it defaults to Power BI.",
    more: "who-wins",
  },
  "owner.hidden": {
    text: "Whether a field is hidden in report view. Defaults to Power BI.",
    more: "who-wins",
  },

  // Job page
  "job.preview": {
    text: "Works out what a run would do right now and shows the plan. Nothing is written.",
    more: "preview-and-run",
  },
  "job.runNow": {
    text: "Run the job once now, outside its schedule. It applies what the policy allows, just like a scheduled run, and takes a few minutes when it writes to Fabric.",
    more: "preview-and-run",
  },
  "job.pause": {
    text: "Pause stops the job's schedule; Resume starts it again. Resume also clears a Failed or Orphaned status once the cause is fixed.",
    more: "pause",
  },
  "job.adopt": {
    text: "Take both sides exactly as they are now as the new baseline. Use it for a new job, or after big manual changes you want to keep. It doesn't change either side. Needs PBIPGEN_SYNC_ADMIN.",
    more: "adopt-baseline",
  },
  "job.unlock": {
    text: "Clears the lock a killed or crashed run left behind. Without it the lock expires after 30 minutes and runs show Skipped meanwhile. Only use it when no run is in progress. Needs PBIPGEN_SYNC_ADMIN.",
    more: "unlock",
  },
  "job.reason": {
    text: "Why you approved or rejected the item. It is saved in the audit log, and it is required to approve a change that cannot be translated automatically.",
    more: "review-queue",
  },
  "job.runMode": {
    text: "Run applies changes. Adopt takes a new baseline. Previews aren't listed because they change nothing.",
    more: "preview-and-run",
  },
  "job.rollback": {
    text: "Re-bases the job on an earlier baseline snapshot. The next run re-plans from it; neither Snowflake nor Power BI is changed by the roll back itself.",
    more: "roll-back",
  },
  "job.auditRole": {
    text: "The Snowflake role that acted. Scheduled runs act as the role that owns the job's task.",
    more: "roles",
  },
  "job.pauseAll": {
    text: "The account-wide kill switch. Every job's runs are skipped until someone resumes all jobs. Each job's own paused state is kept.",
    more: "pause",
  },

  // Plan and diffs
  "plan.toPbi": {
    text: "Changes from Snowflake that this run writes to the Power BI model.",
    more: "how-sync-works",
  },
  "plan.toSv": {
    text: "Changes from Power BI that this run writes to the semantic view. Only writer jobs have these.",
    more: "writer-vs-read-only",
  },
  "plan.review": {
    text: "Changes that wait for a person: both sides changed, the owner is Ask a person, or a DAX change has no SQL equivalent yet.",
    more: "review-queue",
  },
  "plan.held": {
    text: "Risky changes held even on automatic jobs, like a delete or rename that would break a report. Approve them in the review queue.",
    more: "review-queue",
  },
  "plan.skipped": {
    text: "Parts of the plan left for a later run, such as measures over the per-run limit.",
    more: "sync-policy",
  },
  "diff.base": {
    text: "The value at the last successful sync (the baseline). Comparing each side with it shows which side changed.",
    more: "how-sync-works",
  },
  "diff.sv": { text: "The value in the Snowflake semantic view now." },
  "diff.pbi": { text: "The value in the Power BI semantic model now." },

  // Sync list and summary
  "stats.total": { text: "All sync jobs you can see." },
  "stats.active": { text: "Jobs running on their schedule." },
  "stats.paused": { text: "Jobs whose schedule is on hold, by a person or by Pause all.", more: "pause" },
  "stats.failing": {
    text: "Jobs that are failing or orphaned, or whose last run failed. Open the job to see the detail.",
    more: "failing-job",
  },
  "stats.openReview": { text: "Changes waiting for a decision across all jobs.", more: "review-queue" },
  "list.direction": {
    text: "One-way (→): Snowflake changes go to Power BI only. Two-way (⇄): a writer job can also write Power BI changes back to the view.",
    more: "writer-vs-read-only",
  },
  "list.schedule": { text: "When the job's Snowflake task runs.", more: "schedules" },
  "list.review": { text: "Open review items for the job.", more: "review-queue" },
  "list.status": { text: "The job's state. Hover a status chip's ⓘ on the job page for what it means.", more: "statuses" },

  // Publish wizard
  "publish.sp": {
    text: "Publish as the app's Entra ID app registration. The service principal must be a member of the workspace. Nobody needs to sign in, and sync jobs use the same identity.",
    more: "publish-to-fabric",
  },
  "publish.device": {
    text: "Publish as yourself. You get a short code to enter at microsoft.com/devicelogin; the model is then owned by your account.",
    more: "sign-in-problems",
  },
  "publish.workspace": {
    text: "Only workspaces on Fabric or Premium capacity are listed, because the Fabric API can't create models elsewhere.",
    more: "publish-errors",
  },
  "publish.modelName": {
    text: "The semantic model's name in the workspace. If a model with this name exists it is updated in place; otherwise a new one is created.",
  },
  "publish.storageMode": {
    text: "How Power BI gets the data, set on the view page: Import copies it on refresh, DirectQuery queries Snowflake live, Dual can do both. Use Change to pick it per table.",
    more: "storage-modes",
  },
  "publish.respectEdits": {
    text: "If someone edited the model in Fabric since the last publish, the plan stops with an error and nothing is changed, instead of overwriting their edits.",
    more: "publish-to-fabric",
  },
  "publish.keepOrphans": {
    text: "Tables and measures that are no longer in the semantic view are left in the model. Deleting them is the default; keep them if reports still use them.",
  },
  "publish.connection": {
    text: "The Fabric connection (with Snowflake credentials) the model uses to query. Leave it on automatic to pick the connection that matches the Snowflake server (PBIGEN134 if none does).",
    more: "publish-errors",
  },
  "publish.refresh": {
    text: "Runs automatically when Import or Dual tables exist, once the model is bound, so they have data straight away. DirectQuery-only models skip it. A refresh that fails reports PBIGEN137.",
    more: "publish-errors",
  },

  // View wizard
  "view.storageMode": {
    text: "The model-wide default for every table. You can override single tables on the Storage step.",
    more: "storage-modes",
  },
  "view.tableMode": {
    text: "This table's storage mode. Overrides the model-wide preset for this table only.",
    more: "storage-modes",
  },
  "view.limitedRel": {
    text: "A relationship between an Import and a DirectQuery table becomes limited: it works but filters less efficiently. Allow it to stop the PBIGEN085 error, or make one side Dual.",
    more: "storage-modes",
  },
  "view.tables": { text: "Tables in the generated model, one per logical table in the semantic view." },
  "view.relationships": {
    text: "Relationships read from the semantic view. The diagram shows the many (crow's-foot) and one ends; dashed lines are inactive or limited.",
  },
  "view.overrides": { text: "Tables whose storage mode you changed from the preset.", more: "storage-modes" },
  "view.diagnostics": {
    text: "Errors, warnings and notes from generating the model. Each has a PBIGEN code; errors stop the download and publish.",
    more: "publish-errors",
  },
  "view.files": { text: "The PBIP files that will be downloaded or published. Open one to read it." },
  "view.download": {
    text: "Download a zip of the PBIP project to open in Power BI Desktop. Nothing is sent to Fabric.",
    more: "workflow",
  },
  "view.publish": {
    text: "Create or update the semantic model in a Fabric workspace directly, then optionally bind and refresh it.",
    more: "publish-to-fabric",
  },
} as const satisfies Record<string, Tip>;

const STATUS_TIPS = Object.fromEntries(
  Object.entries(STATUS_GLOSSARY).map(([s, text]) => ["status." + s, { text, more: "statuses" }]),
) as Record<`status.${StatusName}`, Tip>;

export const TIPS: Record<keyof typeof BASE_TIPS | `status.${StatusName}`, Tip> = { ...BASE_TIPS, ...STATUS_TIPS };
export type TipKey = keyof typeof TIPS;

/** The tooltip for a status, or undefined when the status is not one the glossary knows. */
export function statusTip(status: string): Tip | undefined {
  return (STATUS_GLOSSARY as Record<string, string>)[status.toUpperCase()] !== undefined
    ? TIPS[("status." + status.toUpperCase()) as TipKey]
    : undefined;
}

export const HELP_SECTIONS: HelpSection[] = [
  // Getting started
  {
    id: "what-it-does",
    title: "What PBIP Studio does",
    group: "Getting started",
    body: [
      { p: "PBIP Studio turns a Snowflake semantic view into a Power BI semantic model. You keep one governed definition of your tables, relationships and metrics in Snowflake, and get a Power BI model without rebuilding it by hand." },
      { list: [
        "Download the model as a PBIP project and open it in Power BI Desktop.",
        "Publish it straight to a Fabric workspace, bound to a Snowflake connection.",
        "Keep it in step with a scheduled sync, so later changes flow across without republishing.",
      ] },
      { p: "Metrics become DAX measures, relationships keep their direction and cardinality, and anything that can't be translated is reported as a diagnostic with a PBIGEN code rather than silently dropped." },
    ],
  },
  {
    id: "workflow",
    title: "From semantic view to Power BI",
    group: "Getting started",
    body: [
      { list: [
        "On Home, choose a semantic view. You see the views your Snowflake role can describe.",
        "Model: check the tables, relationships and diagram that were read from the view.",
        "Storage: pick a storage mode for the model, and override single tables if you need to.",
        "Review: read the diagnostics and look through the generated files.",
        "Deliver: download the PBIP, or continue to publish.",
        "Publish: choose an identity and a workspace, review the plan, and publish.",
        "History lists everything published from the app, with the identity and result.",
      ], ordered: true },
      { callout: "Nothing is written to Fabric until the last Publish step. Everything before it is a preview.", tone: "info" },
    ],
  },
  {
    id: "publish-to-fabric",
    title: "Publishing to Fabric",
    group: "Getting started",
    body: [
      { p: "Publishing creates the semantic model in a workspace, or updates it in place when a model with that name already exists. The plan step shows whether it is new or an update and lists every file that will be sent." },
      { terms: [
        ["Service principal", "Publishes as the app registration your admin set up. It must be a member of the workspace. Sync jobs use the same identity."],
        ["Sign in with Microsoft", "Publishes as you, through a one-time device code. Use it when the service principal isn't a member of the workspace."],
        ["Stop on conflicting edits", "If someone changed the model in Fabric since the last publish, the plan stops instead of overwriting their work."],
        ["Bind and refresh", "The model is bound to a Fabric connection that holds the Snowflake credentials; optionally it is refreshed straight after."],
      ] },
      { p: "To keep a published model up to date after this, create a [sync job](#how-sync-works) for it." },
    ],
  },

  // Sync
  {
    id: "how-sync-works",
    title: "How sync works",
    group: "Sync",
    body: [
      { p: "A sync job pairs one semantic view with one Power BI semantic model and runs on a schedule. On each run it compares three versions of every field (a measure's expression, a column's description, and so on):" },
      { terms: [
        ["Baseline", "Both sides as they were at the last successful sync."],
        ["Snowflake", "The semantic view now."],
        ["Power BI", "The semantic model now."],
      ] },
      { p: "If only one side differs from the baseline, that side changed, and the change is copied across (if the [policy](#sync-policy) allows it). If both changed the same field, the [owner table](#who-wins) decides, or the change waits in the [review queue](#review-queue). After a successful run the baseline moves forward." },
      { callout: "A job needs a baseline before its first run. New jobs start as Needs adoption; see [Adopt baseline](#adopt-baseline).", tone: "info" },
    ],
  },
  {
    id: "writer-vs-read-only",
    title: "Writer and read-only jobs",
    group: "Sync",
    body: [
      { p: "Every job copies Snowflake changes to Power BI. A writer job can also copy Power BI changes back into the semantic view." },
      { terms: [
        ["Read-only (→)", "The semantic view is never changed. An edit made in Power BI is reverted, kept or held for review, as set by \"Power BI edits on a read-only job\"."],
        ["Writer (⇄)", "Power BI changes may be written to the view. By default they wait for an admin's approval; turn on auto-apply to write them straight away."],
      ] },
      { p: "Only one job per semantic view can be the writer (PBIGEN152), so two models can't fight over the same view. Other models built on that view should use read-only jobs." },
      { p: "New DAX measures are only written back once a SQL equivalent exists and both return the same numbers on test queries (see tolerance under [policy](#sync-policy))." },
    ],
  },
  {
    id: "schedules",
    title: "Schedules and warehouses",
    group: "Sync",
    body: [
      { p: "Each job is a Snowflake task: a scheduled job inside Snowflake that calls the sync procedure. Its schedule is cron, shown in plain words in the form. The default is 7 minutes past every hour, in UTC." },
      { list: [
        "The shortest interval is 15 minutes.",
        "A run with nothing to do (No-op) finishes quickly. A run that writes to Fabric takes a few minutes.",
        "The warehouse is the Snowflake compute the task uses. It is billed only while running, so a small warehouse is usually fine.",
        "Changing the schedule or warehouse re-creates the task when you save.",
      ] },
    ],
  },
  {
    id: "sync-policy",
    title: "The sync policy",
    group: "Sync",
    body: [
      { p: "The policy controls what a run may do on its own. Defaults suit most jobs; only values you change are saved." },
      { terms: [
        ["Apply Snowflake changes without review", "On by default. Turn it off to review every change before it reaches Power BI."],
        ["Apply Power BI changes without review", "Writer jobs only, off by default. When off, Power BI changes to the view wait for approval."],
        ["Refresh the model after writing", "Off by default. Refreshes the model after the run changes it, so Import data matches the new definition."],
        ["Power BI edits on a read-only job", "Revert (default) puts the Snowflake version back; Keep leaves the edit; Hold sends it to review."],
        ["Most measures changed per run", "Default 25. Caps how many Power BI measures one run translates for Snowflake; any beyond it are left for review."],
        ["Numeric tolerance", "Default 1e-6. A Power BI measure and its proposed Snowflake metric must agree within this relative difference before the metric is written (PBIGEN154 otherwise)."],
      ] },
    ],
  },
  {
    id: "who-wins",
    title: "When both sides change",
    group: "Sync",
    body: [
      { p: "When the same field changed in Snowflake and in Power BI since the last sync, the owner table picks the result for each kind of change:" },
      { terms: [
        ["Snowflake wins", "The semantic view's value is kept and copied to Power BI."],
        ["Power BI wins", "The model's value is kept (and written to the view if the job is a writer)."],
        ["Ask a person", "The change goes to the review queue (PBIGEN139)."],
      ] },
      { p: "The defaults keep calculations governed in Snowflake, leave presentation (formats, folders, hidden) to Power BI, and ask about anything that could break a report: adds, deletes, renames and descriptions." },
    ],
  },
  {
    id: "review-queue",
    title: "The review queue",
    group: "Sync",
    body: [
      { p: "Changes the job won't make on its own wait on the job page for an approve or reject. Each item shows the baseline, Snowflake and Power BI values side by side, with the changed values marked." },
      { list: [
        "Conflicts: both sides changed and the owner is Ask a person (PBIGEN139).",
        "Untranslatable: a DAX change with no SQL equivalent yet (PBIGEN140). Approving needs a reason.",
        "Held: a delete or rename that would break a report or Cortex agent (PBIGEN141), or a likely rename (PBIGEN142).",
      ] },
      { p: "Approving or rejecting needs `PBIPGEN_SYNC_ADMIN`. Every decision and its reason are recorded in the audit log." },
    ],
  },
  {
    id: "preview-and-run",
    title: "Preview and Run now",
    group: "Sync",
    body: [
      { p: "Preview works out what a run would do right now and shows the plan: how many changes go to Power BI, to Snowflake, to review, and how many are held. Nothing is written." },
      { p: "Run now does a real run outside the schedule. It is the same as a scheduled run, but acts as you rather than as the task's owner role." },
    ],
  },
  {
    id: "adopt-baseline",
    title: "Adopt baseline",
    group: "Sync",
    body: [
      { p: "Adopting takes both sides exactly as they are now as the new baseline. Neither side is changed. Use it:" },
      { list: [
        "For a new job, which starts in Needs adoption (PBIGEN143) and syncs nothing until adopted.",
        "After large manual changes on both sides that you want to keep as they are.",
      ] },
      { callout: "Differences that exist when you adopt are accepted as-is and won't be synced. Preview first if you're not sure the two sides match.", tone: "warn" },
      { p: "Needs `PBIPGEN_SYNC_ADMIN`." },
    ],
  },
  {
    id: "unlock",
    title: "Unlock a job",
    group: "Sync",
    body: [
      { p: "Only one run per job happens at a time, using a lock. If a run is killed (for example the warehouse was suspended mid-run) the lock stays behind; it expires on its own after 30 minutes, and runs show Skipped (PBIGEN145) until then." },
      { p: "Unlock clears it straight away. Only use it when you're sure no run is in progress. It needs `PBIPGEN_SYNC_ADMIN` and is recorded in the audit log." },
    ],
  },
  {
    id: "pause",
    title: "Pause, resume and Pause all",
    group: "Sync",
    body: [
      { p: "Pausing a job stops its schedule; scheduled runs are skipped (PBIGEN149) until you resume it. Resume is also how a Failed or Orphaned job is cleared once the cause is fixed." },
      { p: "Pause all is the account-wide switch on the Sync page: every job is skipped until Resume all. Each job keeps its own paused state underneath." },
    ],
  },
  {
    id: "roll-back",
    title: "Roll back and audit",
    group: "Sync",
    body: [
      { p: "Each successful run saves a numbered baseline. Roll back makes an earlier one current; the next run then re-plans from it, which can re-apply changes made since. The roll back itself doesn't change Snowflake or Power BI." },
      { p: "The audit log is append-only. It records every run, decision, unlock, roll back and failed notification, with the user and Snowflake role that acted." },
    ],
  },

  // Reference
  {
    id: "statuses",
    title: "Statuses",
    group: "Reference",
    body: [
      { p: "Jobs, runs and review items share one set of statuses. Green is fine, amber needs a look, red needs action." },
      { glossary: "statuses" },
    ],
  },
  {
    id: "storage-modes",
    title: "Storage modes",
    group: "Reference",
    body: [
      { p: "The storage mode decides whether Power BI copies data from Snowflake or queries it live. Set a preset for the model and override single tables on the Storage step." },
      { glossary: "storage" },
      { callout: "A relationship between an Import table and a DirectQuery table is limited in Power BI. The preview fails with PBIGEN085 unless you make one side Dual or tick \"Allow limited relationships\".", tone: "warn" },
    ],
  },
  {
    id: "glossary",
    title: "Glossary",
    group: "Reference",
    body: [{ glossary: "terms" }],
  },

  // Troubleshooting
  {
    id: "roles",
    title: "Roles and permissions",
    group: "Troubleshooting",
    body: [
      { p: "What you see depends on your Snowflake role. Ask your Snowflake admin for the role you need." },
      { terms: [
        ["Any role", "Browse semantic views you can DESCRIBE, download PBIPs, and publish."],
        ["PBIPGEN_SYNC_VIEWER", "See sync jobs, their runs and audit, and preview."],
        ["PBIPGEN_SYNC_ADMIN", "Create, edit, pause and run jobs; adopt, unlock and roll back; approve or reject review items."],
        ["Task owner role", "Scheduled runs act as the role that owns the job's Snowflake task. It needs access to the view, the Fabric secret and the sync tables."],
      ] },
    ],
  },
  {
    id: "sync-not-installed",
    title: "Sync is not installed",
    group: "Troubleshooting",
    body: [
      { p: "The Sync page says sync is not installed when the sync procedures and tables aren't in the app's schema, or your role can't see them." },
      { list: [
        "An admin runs `sql/sync.sql` once in the app's schema.",
        "Your role is granted `PBIPGEN_SYNC_VIEWER` (to look) or `PBIPGEN_SYNC_ADMIN` (to manage jobs).",
        "Reload the Sync page.",
      ], ordered: true },
    ],
  },
  {
    id: "failing-job",
    title: "A sync job is failing",
    group: "Troubleshooting",
    body: [
      { p: "Open the job: Status detail and the Runs table show the last error and its PBIGEN code. A job retries on schedule (Retry) and becomes Failed after 3 failures in a row, which stops its runs." },
      { terms: [
        ["PBIGEN146 / 147", "The view or the model was deleted: the job is Orphaned. Restore it or delete the job; Resume once it's back."],
        ["PBIGEN148", "Fabric refused the service principal secret. An admin updates the secret, then you resume the job."],
        ["PBIGEN150", "The model was edited outside Power BI into a shape that can't be read: the job is Blocked."],
        ["PBIGEN151", "The patched view failed Snowflake's checks; nothing was written and the change is in review."],
        ["PBIGEN152", "Two jobs are writers for the same view. Make one of them read-only."],
      ] },
      { p: "Fix the cause, then press Resume job." },
    ],
  },
  {
    id: "skipped-runs",
    title: "Runs say Skipped",
    group: "Troubleshooting",
    body: [
      { list: [
        "The job, or all jobs, is paused (PBIGEN149). Resume it.",
        "Another run holds the lock (PBIGEN145). Wait for it, or if a run was killed, wait 30 minutes or use [Unlock](#unlock).",
      ] },
    ],
  },
  {
    id: "no-views",
    title: "No semantic views found",
    group: "Troubleshooting",
    body: [
      { p: "Home lists the semantic views your current Snowflake role can describe. If it's empty, ask for USAGE on the database and schema and SELECT on the semantic view, or switch to a role that has them." },
    ],
  },
  {
    id: "publish-errors",
    title: "Publish errors (PBIGEN130-137)",
    group: "Troubleshooting",
    body: [
      { terms: [
        ["PBIGEN130", "The identity can't access the workspace. Add the service principal (or you) as a workspace member."],
        ["PBIGEN131", "The workspace isn't on Fabric or Premium capacity."],
        ["PBIGEN132", "The app couldn't reach Fabric. The external access integration may be missing a host."],
        ["PBIGEN133", "Fabric refused the request; the message has Fabric's reason."],
        ["PBIGEN134", "No Fabric connection matches the Snowflake server, or the model has several sources. Pick a connection."],
        ["PBIGEN135", "Taking over or binding the model failed; the identity may not own it."],
        ["PBIGEN136", "invalid_client: the service principal secret is wrong or expired."],
        ["PBIGEN137", "The refresh failed. The connection's Snowflake role may lack SELECT on the tables."],
      ] },
      { p: "The Diagnostics page lists every PBIGEN code." },
    ],
  },
  {
    id: "sign-in-problems",
    title: "Sign-in problems",
    group: "Troubleshooting",
    body: [
      { p: "If a sign-in option is greyed out, the app isn't configured for it; the reason is shown beneath the choices. Device sign-in needs an app registration with public client flows enabled. Service principal publishing needs the Fabric secret your admin stores in Snowflake." },
      { p: "If the device code expires, cancel and start again; codes last about 15 minutes." },
    ],
  },
];
