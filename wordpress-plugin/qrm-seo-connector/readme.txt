=== QRM SEO Connector ===
Requires at least: 5.6
Requires PHP: 7.4
Stable tag: 1.1.0
Tested up to: 7.2 (scratch site only: WordPress 7.2, Elementor 4.4.3, PHP 8.4, SQLite)
License: MIT

Lets the QRM SEO Platform read and write SEO metadata of Yoast SEO and Rank Math, and change single approved text settings of
Elementor widgets, through permission-protected REST endpoints.

== Why it is needed ==

* Yoast SEO's REST API (yoast_head_json) is read-only.
* Rank Math has no public REST route for writing SEO metadata, and reads it only with Headless CMS Support enabled.
* All in One SEO documents writing the title and description through aioseo_meta_data on /wp/v2 routes, so it does not need this plugin.

== Endpoints (namespace qrm-seo/v1) ==

* GET  /status                      - version, detected SEO plugin, writable fields (needs edit_posts or edit_pages)
* GET  /seo?type=page&ids=1,2,3     - SEO fields of several posts (only posts the user may edit)
* GET  /seo/pages/{id}, /seo/posts/{id}  - SEO fields of one post (needs edit_post for that post)
* POST /seo/pages/{id}, /seo/posts/{id}  - update title, description, canonical, robots {noindex, nofollow}; an empty string clears a field

Since 1.1 (Elementor; every route needs edit_post for that page or post):

* GET  /elementor/pages/{id}[?raw=1]         - the page's supported widget texts (heading title, text editor, icon list items) with
                                               element ID, setting path, HTML tag, dynamic/global/placeholder flags, image widgets
                                               with their Media Library ID; with raw=1 also the complete _elementor_data (for backups)
* POST /elementor/pages/{id}/patch           - change ONE setting: {base_hash, element_id, path, expected, value}
* POST /elementor/pages/{id}/restore         - restore a complete backup: {raw, expected_hash, force}
  (the same routes exist under /elementor/posts/{id})

How changes are saved: only through Elementor's own document API (Plugin::$instance->documents->get($id)->save()), so Elementor's
sanitising, CSS regeneration, cache clearing and WordPress revisions all happen as when a person saves in the editor. The
_elementor_data meta field is never written directly.

A patch is refused (nothing is saved) when: the page is not built with Elementor or Elementor is older than 3.0; the user may not
edit it in Elementor; another user holds the edit lock (HTTP 423); the page's Elementor data changed since it was read (base_hash,
HTTP 409); the widget ID is missing or duplicated; the widget is a global widget; the setting uses a dynamic tag; the current text
is not the expected text; the widget type or setting path is not supported.

== Security ==

Every route requires an authenticated user (use a WordPress Application Password for a user with the Editor role).
Values are sanitised with sanitize_text_field / esc_url_raw (SEO fields); Elementor text goes through Elementor's own save and
sanitising. No other data is read or changed. No credentials are stored by the plugin. Uninstalling removes nothing
and leaves the SEO plugin's data as it is.

== Status ==

Written against the documented meta keys of Yoast SEO (_yoast_wpseo_title, _yoast_wpseo_metadesc, _yoast_wpseo_canonical,
_yoast_wpseo_meta-robots-noindex/-nofollow) and Rank Math (rank_math_title, rank_math_description, rank_math_canonical_url,
rank_math_robots). The SEO routes have not yet been run against Yoast SEO or Rank Math. The Elementor routes were tested on a
scratch WordPress 7.2 with Elementor 4.4.3 (container and legacy section layouts): publish, read-back verification, conflicts,
widget-level rollback and full restore. The edit-lock refusal is covered by the platform's automated tests only. Test on a
staging copy of your site first.

== Installation ==

1. In the QRM SEO Platform, WordPress Automation > Connection, download the companion plugin zip.
2. In WordPress (as an administrator): Plugins > Add New > Upload Plugin, choose the zip, Install, Activate.
   (Or copy the qrm-seo-connector folder to wp-content/plugins/ and activate it.)
3. The platform keeps using the Editor account's Application Password; no new credentials are needed.
4. In the platform press "Test connection": the connection then shows Companion plugin "Active (v1.1.0)" and
   Elementor publishing "Supported (Elementor <version>)".
5. Run a sync (or "check content" on an Elementor page). Each recommendation is then marked "Publishable automatically",
   "Needs manual review" or "Not supported", with the exact reason.

To remove it: deactivate and delete the plugin. Nothing is left behind; pages keep their content.
