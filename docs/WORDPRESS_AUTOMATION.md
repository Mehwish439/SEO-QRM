# WordPress Automation

**Where:** AI Optimization → WordPress Automation (`/wordpress`).

**What it does:** connects a WordPress site to a project and syncs its pages and posts. The AI then suggests SEO changes. A person reviews and approves them, and only approved versions are published. Every publish is backed up, read back to verify it, compared before and after, and can be rolled back.

**Nothing is written to WordPress without a human approval of the exact version being published.**

## 1. How it fits the platform

| Piece | Reused from | Added |
|---|---|---|
| Recommendations and approval | `opt_changes` with its workflow, audit log and versions (AI Optimization) | `version`, `approved_version`, `approved_hash`, `approved_by/at`, `rejection_reason`, `wp_page_id` columns |
| AI | `ai_manager.resolve(..., "page_optimizer")` and the configured providers | WordPress-specific prompt and output validation (`app/wordpress/recommend.py`) |
| Audit score | Crawler parser, `check_page`, `check_url` and `PAGE_PENALTY`. **Same formula, unchanged.** | Single-page runner (`app/wordpress/audit.py`) |
| Search performance | Search Console rows and `optimization.results` (window figures, verdict against the site trend) | 7 / 14 / 28 / 90-day windows per operation |
| Security | Fernet encryption, SSRF guard, no-redirect HTTP client, rate limiter, job runner, owner-based access | — |

New tables (migration `0011`, reversible):

| Table | Holds |
|---|---|
| `wp_connections` | One connection per project |
| `wp_pages` | Synced pages and posts |
| `wp_sync_runs` | Sync history |
| `wp_operations` | Publish and rollback operations |
| `wp_snapshots` | Backups: insert-only, never overwritten |
| `seo_comparisons` | Before/after results |

## 2. Connect your real WordPress site safely: step by step

Try everything on a **staging copy** of the site first if you have one. Only the steps marked "writes" change the site, and each of those needs your approval in the platform.

1. **Create a dedicated WordPress user** with the **Editor** role. Administrator is not needed; least privilege is better. This user needs:
   - `edit_pages`, `edit_posts`, `edit_published_pages` and `edit_published_posts` to change live content;
   - `upload_files` for image alt text.
2. **Create an Application Password** for that user:
   - Go to Users → Profile → *Application Passwords*, enter a name ("QRM SEO Platform") and click *Add New Application Password*.
   - Copy the 24-character password.
   - Application Passwords need HTTPS and WordPress 5.6 or later. Some security plugins disable them; re-enable them for this user if the field is missing.
3. **Never use your normal WordPress login password.** The platform refuses anything that doesn't look like an Application Password. It stores the password encrypted and never shows it again.
4. In the platform, select the project, open **WordPress Automation → Connection**, and enter:
   - the site address (`https://…`),
   - the username,
   - the Application Password.

   Then click **Save & test**. The test reports:
   - the user's roles and what the user can edit;
   - whether drafts can be read;
   - which SEO plugin was detected, and which SEO fields can be written.
5. **SEO plugin fields:**
   - **All in One SEO:** title and description can be written with no extra plugin.
   - **Yoast SEO and Rank Math:** their REST output is read-only, so title, description and canonical are shown as *not writable*. To write them, install the companion plugin:
     1. Click *Download plugin (.zip)*.
     2. In WordPress, go to Plugins → Add New → Upload, then activate **QRM SEO Connector**.
     3. Click *Test connection* again.

     **The companion plugin has not been run on a real WordPress installation yet** (see section 7). Try it on staging first.
6. **Synced pages → Full sync.** This reads pages, posts and drafts, with their SEO fields, headings, images, links, categories, tags and featured images. It does not write anything. Later syncs can use *Sync changes*, which reads only modified items. Fields the site does not expose are listed and shown as "Not available"; they are never reported as synced.
7. **Select one or two pages → Analyse with AI.** The platform audits each public page, then asks your configured AI provider for suggestions. It does not write anything.
8. **AI recommendations:** open one to see:
   - current vs suggested, side by side;
   - the measured evidence;
   - the data that was not available;
   - the risks and the confidence level.

   You can edit it (this creates a new version), reject it with a reason, or **Approve version N**.
9. **Publish to WordPress** (writes): start with a low-risk change, such as the meta description of a page you can check easily. The platform then runs these steps:
   1. checks the connection;
   2. checks that the approval matches the current version;
   3. reads the latest page;
   4. checks for conflicts (stops if the page or field changed since the suggestion);
   5. stores a backup snapshot;
   6. sends only the approved field;
   7. reads the item back from WordPress and compares it;
   8. records the result;
   9. re-audits the public page and stores the comparison.
10. **Publishing history:** open the operation to see each step, the Operation ID, the saved value, and whether the public page shows it yet. Page caches and CDNs can delay this; use *Re-check public page* later.
11. **Roll back** (writes): this restores the value from the backup and verifies it. If someone edited the field after publishing, the platform asks before overwriting that edit.
12. **Revoke access at any time:** use *Disconnect* in the platform, or revoke the Application Password in WordPress. Synced data and history are kept.

## 3. What can be read and written

| Element | Read | Write | Notes |
|---|---|---|---|
| SEO title / meta description | Yoast `yoast_head_json`, Rank Math `getHead` (needs *Headless CMS support* enabled), AIOSEO `aioseo_head_json`, or the companion plugin | AIOSEO: native. Yoast / Rank Math: companion plugin only. | Without a writer the field is marked *not writable* and cannot be published |
| Canonical | Same sources | Companion plugin (Yoast / Rank Math) | High impact: needs an explicit confirmation; the interface approves it only one item at a time. Suggested only when the audit measured a canonical problem. |
| Robots (noindex/nofollow) | Read and shown | **Never written** | |
| Post title (often the H1) | `title.raw` | `POST /wp/v2/{type}/{id}` `title` | |
| Headings, paragraphs, internal links, in-content image alt text | `content.raw` (edit context) | Exact-fragment patch of `content`; block markup is preserved | The fragment must occur exactly once, otherwise publishing stops |
| Featured image alt text | Media item | `POST /wp/v2/media/{id}` `alt_text` | |
| Slug, status, categories, tags | Read | **Never written** | Publication status is never sent and is checked after every write |

**Page builders:**
- Elementor, Beaver Builder, Bricks and Oxygen keep the visible page in their own data, not in the WordPress content field.
- When the public audit detects one of them, content changes (headings, paragraphs, links, in-content alt text) are marked *manual only*, and publishing them is refused.
- SEO title and description still work.
- After any publish, the public page is checked for the new value. *Saved in WordPress but not visible* is shown separately from *verified*.

## 4. Before/after and Search Console

- **Before/after:** this is the platform's **single-page** audit with the same rules and penalties. Site-wide rules (duplicates across pages, orphan pages, sitemaps) are excluded both before and after, so the two scores are comparable. It reports issues resolved, newly introduced and remaining, the score difference, and metadata, heading, link and image changes.
- **An audit score increase is not a ranking improvement.**
- **Search performance:** this is a separate panel per operation. It compares clicks, impressions, CTR and position for the page over a 7, 14, 28 or 90-day window before and after publishing, relative to the whole site. Its result is one of:
  - *Improved*,
  - *Declined*,
  - *Remained stable*,
  - *Not enough data yet*,
  - *Waiting for Search Console data*.

  Search Console data arrives 2–3 days late.
- **The 58 → 82 example in the original specification is illustrative only.** The platform shows only measured scores, or "Not available".

## 5. Safety rules built in

- **Approval is bound to a version.** Any edit, AI revision or variation change creates a new version and withdraws the approval.
- **Publishing is idempotent:**
  - The same approval is never sent twice, and each operation has a unique ID.
  - Writes are never retried automatically. After a timeout, the platform reads the page back before deciding anything.
  - A retry first checks whether the value is already saved.
- **Verification:** success is recorded only after reading the value back from WordPress. A request that WordPress accepted but did not save becomes *Not saved by WordPress*.
- **Operations:**
  - Only one operation runs on a page at a time.
  - Operations interrupted by a restart are marked failed, never successful.
- **Credentials and network:**
  - Credentials are encrypted at rest and never appear in API responses, logs or errors.
  - Connections require HTTPS, private and loopback addresses are refused (SSRF guard), and redirects are not followed.
- **Access and limits:**
  - Every route checks that the project belongs to the signed-in user.
  - Rate limits are 10 connection tests, 30 publish requests and 30 page audits per minute per user.

## 6. API

All routes are under `/api` and require a signed-in user.

- **Connection:**
  - `GET /wordpress/connections`
  - `GET`, `PUT` and `DELETE /sites/{id}/wordpress`
  - `POST /sites/{id}/wordpress/test`
  - `GET /wordpress/companion-plugin`
- **Sync and pages:**
  - `POST /sites/{id}/wordpress/sync` `{mode: full|incremental}`
  - `GET /sites/{id}/wordpress/sync-runs`
  - `GET /sites/{id}/wordpress/pages`
  - `GET /wordpress/pages/{id}`
  - `POST /wordpress/pages/{id}/audit`
- **Recommendations:**
  - `POST /sites/{id}/wordpress/analyze` `{page_ids, note}`
  - `GET /sites/{id}/wordpress/recommendations`
  - `POST /sites/{id}/changes/bulk-status` `{ids, to, note}`
  - plus the existing `/changes/{id}` routes
- **Publishing:**
  - `POST /sites/{id}/wordpress/publish` `{change_ids}`
  - `POST /changes/{id}/publish`
- **Operations:**
  - `GET /sites/{id}/wordpress/operations`
  - `GET /wordpress/operations/{id}`
  - `POST /wordpress/operations/{id}/retry`
  - `POST /wordpress/operations/{id}/rollback` `{confirm_overwrite}`
  - `POST /wordpress/operations/{id}/recompare`
  - `GET /wordpress/operations/{id}/performance?window=7|14|28|90`
- **Results:**
  - `GET /sites/{id}/wordpress/overview`
  - `GET /sites/{id}/wordpress/comparisons`

## 7. Known limitations

- **Tested against a local fake WordPress only.** That covers the REST behaviour of WordPress core, AIOSEO, Yoast and Rank Math as documented, and fault injection. No live WordPress site was used.
- **The companion PHP plugin has not been executed:** PHP is not installed in the development environment. Review it and try it on staging first.
- **AIOSEO:** only title and description writes are documented, so canonical cannot be written there.
- **Rank Math** reading needs *Headless CMS support* (Rank Math → General Settings → Others), or the companion plugin.
- **Approval is owner-based.** The platform has no team or project roles yet, so the project owner is the approver.
- **Page caches and CDNs** can delay the after-audit; use *Re-check public page*.
- **Page-builder detection** relies on public HTML markers. Builders other than the four listed are not detected, but the public visibility check still flags changes that don't appear.
