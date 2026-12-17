# Media storage

Uploaded files live in one S3 bucket. This page covers where they go, how the frontend uploads
images, and when files are deleted. Settings are the `STORAGE_*` variables in `.env.example`.

## Layout

`STORAGE_ENV` (here `dev`) prefixes every key. Database rows store the name after `public/` or
`private/`.

```
<bucket>/
└── dev/
    ├── public/                                  # anyone can read, served by the CDN
    │   └── assets/
    │       ├── organizations/<slug>/            # logo_<id>.png, image_<id>.jpg
    │       ├── use_cases/<title-public id>/     # logo_<id>.png, image_<id>.webp
    │       ├── collaboratives/<title-public id>/ # logo_<id>.png, cover_<id>.jpg, image_<id>.png
    │       ├── publications/<title-public id>/  # file_<32-character id>.pdf, image_<id>.png
    │       ├── datasets/<title-public id>/      # image_<id>.png
    │       ├── ai_models/<title-public id>/     # image_<id>.png
    │       ├── events/<title-public id>/        # image_<id>.png
    │       ├── dataspaces/<slug>/               # logo_<id>.png
    │       ├── catalogs/<slug>/                 # logo_<id>.png
    │       └── users/                           # profile_<id>.jpg
    └── private/                                 # short-lived signed links only
        ├── resources/<dataset id>/<filename>
        ├── chart_images/<chart name>/<extension>/<filename>
        └── asset_uploads/<asset id>             # uploaded, not yet confirmed
```

- Every public upload gets a new id, so a name never points at different content. That is what makes
  it safe to cache: files under `assets/` are sent with `Cache-Control: public, max-age=86400`. The
  CDN can keep serving a deleted file for up to a day.
- If a dataset already has a file with the same name, the new one gets a short suffix, such as
  `census_x7Kp2Qa.csv`.
- Renaming an item doesn't move its files. Later uploads use the new title or slug.
- `image_` folders come from the `name` the frontend sends, or `untitled` if it has no Latin letters
  or digits.
- Files saved under older layouts still work, because each row stores its file's full name.

The paths are built in `api/utils/file_paths.py`.

## Uploading an image from the frontend

For images embedded by URL, such as those in a rich-text editor. The browser sends the file straight
to S3.

1. **Request an upload.** `name` is the item's `urlSlug`; deleting the item later finds its images
   by the public id at the end of it.

   ```graphql
   mutation {
     requestAssetUpload(
       contentType: "image/png"
       usedIn: USE_CASES
       name: "flood-response-k3x9m2qa7b1z"
     ) {
       success
       errors { nonFieldErrors }
       data { url expiresIn maxSizeBytes fields { name value } asset { id } }
     }
   }
   ```

2. **POST the file** to `url` as `multipart/form-data`: every entry in `fields` first, then the file
   as `file`, last. The link is valid for 10 minutes. The bucket's CORS rules must allow `POST` from
   the frontend's origin.

3. **Confirm it.** The server checks the bytes, moves the image to public storage and returns its
   public URL. A file that fails the check is deleted; request a new upload to try again.

   ```graphql
   mutation {
     confirmAssetUpload(assetId: "<asset id>") {
       success
       errors { nonFieldErrors }
       data { id url }
     }
   }
   ```

4. **Delete images no longer used** with `deleteAssets(assetIds: [...])`, at most 100 at a time. It
   deletes all or none; ids that no longer exist are skipped.

**Limits:** JPEG, PNG, GIF or WebP, up to 5 MB. SVG is refused because it can carry scripts. Images
with extreme dimensions (about 179 million pixels or more) are refused too.

**Who can do it:** any signed-in user can request an upload; with an organization header, they need
the `add` role there. The uploader, an admin of the image's organization or a superuser can confirm
or delete it.

**Organization images need the `organization` header** (the organization's slug). It is
the only record of which organization owns the image. Without it, the image stays in storage when the
organization is deleted.

## When files are deleted

| What happens | What is deleted |
|---|---|
| A file is replaced or cleared | The old file |
| A record is deleted | Its files, including those of records deleted with it |
| A dataset, use case, collaborative, publication, AI model or event is deleted | Also its uploaded images, matched by `public_id` |
| An organization is deleted | Also images uploaded for it with `usedIn: ORGANIZATIONS`; its datasets and their files stay |

Files go after the database transaction commits, so a rolled-back change loses nothing. If storage
fails, the request still succeeds and the file name is logged for manual clean-up
(`stored_file_removal_failed` or `asset_file_removal_failed`). `QuerySet.update()` skips all of this.

The code is in `api/signals/media_signals.py` and `api/signals/asset_signals.py`.

## Commands

| Command | What it does |
|---|---|
| `python manage.py delete_abandoned_assets [--hours 24] [--dry-run]` | Deletes uploads never confirmed. Nothing in this repository schedules it yet. |
| `python manage.py move_media_to_new_layout [--only organization] [--limit 5] [--execute]` | Copies older files to this layout. Previews unless `--execute` is given. Keeps the originals, and its output is the only record of their names. Run it when nobody is uploading datasets. |
| `python manage.py migrate_media_to_s3 [--source <dir>] [--execute]` | Brings files from the old disk storage into S3. Run it before `move_media_to_new_layout`. |

An upload link still works for 10 minutes after its image is confirmed or deleted. A file sent again
in that time has no row, so no command finds it. An S3 lifecycle rule that expires
`<STORAGE_ENV>/private/asset_uploads/` would cover this.
