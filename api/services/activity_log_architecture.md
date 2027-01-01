# Organisation activity log

What an organisation's members did, for its admins and owners to read and download.

## Switch

`ORG_ACTIVITY_LOG_ENABLED` (default off). Off: nothing is recorded and every query
refuses, except `activityLogEnabled`, which returns `false`. docker-compose passes
`.env` to the container; recreate the container after changing it. The ECS task
definition lives in AWS, so add the variable there if that deployment is used.

## Writing

| Source | Where |
|---|---|
| GraphQL mutations | `api/services/activity_mutations.py` (`ActivityLogExtension`) |
| Downloads | `activity_log.record_download`, from the download views |
| Auditors added or removed (REST) | `api/views/auditor.py` |
| CSV export | `organizationActivityCsv` itself |

The extension acts on each root mutation field:

1. Looks the field up in `RULES`, `REVIEWS` or `MEMBERSHIPS`.
2. Reads the object the arguments name (so a deleted item keeps its name).
3. Runs the mutation. A raised error, `OperationInfo`, `success: false` or `false`
   is a failure and records nothing.
4. Reads the object again. `changed_fields` is the difference between the two
   reads: names only, empty when nothing really changed.

A new mutation must be added to `RULES` or `EXEMPT`, or
`tests/schema/test_activity_log_guard.py` fails.

Rules:

- The organisation is the object's. Items of individuals are not logged.
- A part (file, block, version, provider, dashboard, access model) is an `EDIT` of its item.
- An update that changes whether an item is public is `PUBLISH` or `UNPUBLISH`.
- Approving a review writes `APPROVE` and then `PUBLISH` or `UNPUBLISH`.
- The same member editing the same item again within 10 minutes updates that row.
- Downloads by a member are named. Anyone else (including a signed-out browser
  following a plain link) is counted in one unnamed row per item per UTC day.
  A superuser who is not a member counts as outside. A PDF opened in the viewer
  is a download; a chart image shown on a page (`Sec-Fetch-Dest: image`) is not.
- Values, arguments, keys, headers, IP addresses and user agents are never stored.
- A failure to write is logged (`org_activity_*_failed`) and the action carries on.

## Reading

`api/schema/activity_log_schema.py`: admins and owners of the header organisation,
and superusers. CSV export is capped at 10,000 rows and cells that a spreadsheet
would read as a formula are prefixed with `'`.

## Retention

Rows older than 365 days are deleted by the first write of the day in each process,
and by `python manage.py purge_org_activity`.

## Rollback

1. Set `ORG_ACTIVITY_LOG_ENABLED=False` and recreate the container. This stops
   writing and reading.
2. To remove the code: revert the frontend merge first (its signed-in downloads
   rely on this backend), then this one.
3. To drop the table: before reverting, run `python manage.py migrate api 0076`.

Reverting the merge also brings back the 500 that signed-in users got on dataset
downloads before this change; keep that fix in `api/views/download_view.py`.
