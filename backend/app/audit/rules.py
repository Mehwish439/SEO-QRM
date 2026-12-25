"""Catalogue of audit rules: severity, category, plain-language explanation and recommended fix."""
from __future__ import annotations

from dataclasses import dataclass

SEVERITIES = ("critical", "high", "medium", "low")
# Points removed from a page's score (0-100) for each rule that fires on it.
PAGE_PENALTY = {"critical": 25, "high": 10, "medium": 4, "low": 1}
# Points removed from the site score for each site-wide rule that fires.
SITE_PENALTY = {"critical": 10, "high": 5, "medium": 2, "low": 0.5}


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    severity: str
    category: str
    description: str
    fix: str
    scope: str = "page"  # page | site


_R = [
    # --- availability / status -------------------------------------------------------------
    ("http_5xx", "Server error (5xx)", "critical", "availability",
     "The URL answered with a 5xx status. Search engines cannot index it and repeated errors reduce crawling.",
     "Check server logs for the failing request, fix the application error or capacity problem, then re-crawl."),
    ("http_4xx", "Broken page (4xx)", "critical", "availability",
     "An internal URL that the site links to or lists in its sitemap returns a 4xx client error (checked with GET).",
     "Restore the page, 301-redirect it to the closest equivalent, or remove every link that points to it."),
    ("fetch_error", "Page could not be fetched", "high", "availability",
     "The request failed for a reason that is not temporary (for example an invalid response), so the page could not be analysed.",
     "Open the URL in a browser and check the server and TLS configuration."),
    ("page_unverified", "Page needs verification (no clear answer)", "medium", "availability",
     "The page timed out, could not be reached, or was rate limited, both during the crawl and in a slower re-check one page at a time. "
     "This is not proof that the page is broken.",
     "Open the URL in a browser. If it works, the server was slow or limiting the crawler: lower the crawl speed and re-crawl. "
     "If it fails, check the server."),
    ("page_access_restricted", "Page refused the crawler (401/403)", "medium", "availability",
     "The server answered 401 or 403 to the crawler, also in a slower re-check. Browsers may still see the page "
     "(security plugins and firewalls often block crawlers).",
     "Open the URL in a browser. If it works, allow the crawler's user agent in the firewall or security plugin; if it is private, "
     "remove links to it and keep it out of the sitemap."),
    ("slow_response", "Slow server response", "medium", "performance",
     "Time to first byte exceeded 1.5 seconds during the crawl (measured from this machine).",
     "Add caching, optimise database queries or use a CDN. Confirm with the Page Speed module."),
    ("html_too_large", "Very large HTML document", "medium", "performance",
     "The HTML document is larger than 1 MB, which slows parsing and wastes crawl budget.",
     "Remove inline data/scripts, paginate long lists and strip unused markup."),
    # --- redirects ---------------------------------------------------------------------------
    ("redirect_loop", "Redirect loop", "critical", "redirects",
     "Following this redirect eventually leads back to a URL already visited, so it never resolves.",
     "Fix the redirect rules so the URL resolves to a final 200 page in a single hop."),
    ("redirect_chain", "Redirect chain", "medium", "redirects",
     "The URL redirects more than once before reaching its destination. Each hop slows users and crawlers.",
     "Point the first URL directly at the final destination."),
    ("redirect_temporary", "Temporary redirect (302/303/307)", "low", "redirects",
     "A temporary redirect does not reliably consolidate signals to the destination.",
     "Use a 301 or 308 if the move is permanent."),
    ("redirect_broken", "Redirect to a broken URL", "high", "redirects",
     "The redirect ends at a URL that returns an error.",
     "Update the redirect target to a working page."),
    ("link_to_redirect", "Internal links pointing to redirects", "low", "links",
     "This page links to internal URLs that redirect. The link still works but wastes a hop.",
     "Update the links to point at the final URL."),
    ("meta_refresh", "Meta refresh redirect", "medium", "redirects",
     "The page uses a <meta http-equiv=\"refresh\"> tag, which is slower and less reliable than an HTTP redirect.",
     "Replace it with a server-side 301 redirect."),
    # --- links -------------------------------------------------------------------------------
    ("broken_internal_link", "Broken internal links", "critical", "links",
     "This page links to internal URLs confirmed as broken: they answer 404/410 (checked with GET), redirect to such a page, "
     "or redirect in a loop. Timeouts and server errors are not counted here.",
     "Fix or remove the links listed, or restore/redirect the target pages."),
    ("broken_external_link", "Broken external links", "medium", "links",
     "This page links to external URLs confirmed as broken: 404/410 (checked with GET), a redirect to such a page, or a loop.",
     "Update or remove the dead links."),
    ("link_unverified", "Links that need verification", "low", "links",
     "Links whose destination gave no clear answer (timeout, 401/403, 429, 5xx, connection or DNS failure), also after a slower "
     "re-check. They are not counted as broken.",
     "Open each destination. Use “Recheck” after fixing, or re-crawl at a lower speed if the server was limiting the crawler."),
    ("broken_image", "Broken images", "high", "images",
     "This page embeds images that return an error.",
     "Fix the image URLs or remove the images."),
    ("nofollow_internal", "Internal links with rel=nofollow", "low", "links",
     "Internal links are marked nofollow, which stops them passing signals inside your own site.",
     "Remove rel=nofollow from internal links unless there is a specific reason."),
    ("empty_anchor", "Links without anchor text", "low", "links",
     "Some links on this page have no text and no image alt text, so they give no context.",
     "Add descriptive anchor text or alt text."),
    ("orphan_page", "Orphan page", "medium", "architecture",
     "No crawled page links to this URL. It was only found in the sitemap, so users and crawlers struggle to reach it.",
     "Link to the page from relevant pages or remove it from the sitemap if it is obsolete."),
    ("deep_page", "Page is deep in the site (more than 4 clicks)", "low", "architecture",
     "The page needs more than four clicks from the start page.",
     "Link to it from higher-level pages, hub pages or an HTML sitemap."),
    ("single_inlink", "Indexable page with only one internal link", "low", "architecture",
     "Only one internal page links here, so the page receives little internal authority.",
     "Add contextual internal links from related pages."),
    # --- indexability ------------------------------------------------------------------------
    ("noindex", "Page is set to noindex", "low", "indexability",
     "A robots meta tag or X-Robots-Tag header tells search engines not to index this page. This is fine if intended.",
     "Remove the noindex directive if the page should appear in search."),
    ("blocked_by_robots", "Linked URL blocked by robots.txt", "low", "indexability",
     "The site links to this URL but robots.txt forbids crawling it.",
     "Allow the URL in robots.txt if it should be crawled, or stop linking to it."),
    ("robots_blocks_site", "robots.txt blocks the whole site", "critical", "indexability",
     "robots.txt disallows crawling of the start page, so search engines cannot crawl the site.",
     "Remove the blanket 'Disallow: /' rule (often left over from a staging environment).", "site"),
    ("robots_missing", "robots.txt not found", "low", "indexability",
     "No robots.txt file was found. It is optional but is the standard place to declare sitemaps.",
     "Create /robots.txt and reference your XML sitemap in it.", "site"),
    ("robots_unreachable", "robots.txt returns a server error", "high", "indexability",
     "robots.txt answered with a 5xx error. Search engines treat this as 'do not crawl anything'.",
     "Make /robots.txt return 200 (or 404 if you have no rules).", "site"),
    ("robots_syntax", "robots.txt contains syntax problems", "low", "indexability",
     "Some lines in robots.txt are not valid directives and will be ignored.",
     "Fix the lines listed in the details.", "site"),
    ("canonical_missing", "Missing canonical tag", "low", "indexability",
     "The page has no rel=canonical. Without it, parameter or duplicate versions may compete.",
     "Add a self-referencing canonical URL."),
    ("canonical_multiple", "Multiple canonical tags", "high", "indexability",
     "More than one rel=canonical tag was found; search engines may ignore all of them.",
     "Keep exactly one canonical tag."),
    ("canonical_broken", "Canonical points to a non-indexable URL", "high", "indexability",
     "The canonical target redirects, returns an error or is itself non-indexable.",
     "Point the canonical at a final, indexable 200 URL."),
    ("canonical_invalid", "Canonical URL is invalid", "high", "indexability",
     "The canonical href is empty or cannot be parsed as an http(s) URL.",
     "Use an absolute, valid URL."),
    ("canonicalised", "Page canonicalised to another URL", "low", "indexability",
     "The canonical tag points to a different URL, so this page is not expected to be indexed. Fine if intended.",
     "Confirm the canonical target is the preferred version."),
    ("canonical_chain", "Canonical chain", "medium", "indexability",
     "The canonical target itself declares a different canonical URL.",
     "Point every duplicate directly at the final canonical URL."),
    ("pagination_canonical", "Paginated page canonicalised to another page", "low", "indexability",
     "A paginated URL (page 2+) points its canonical elsewhere, which can hide deeper items from search engines.",
     "Use self-referencing canonicals on paginated pages."),
    # --- titles / descriptions / headings ----------------------------------------------------
    ("title_missing", "Missing title tag", "high", "content",
     "The page has no <title> or it is empty. The title is the main headline in search results.",
     "Add a unique, descriptive title of roughly 30-60 characters."),
    ("title_multiple", "Multiple title tags", "medium", "content",
     "More than one <title> element was found.", "Keep a single <title> in the <head>."),
    ("title_too_long", "Title too long", "low", "content",
     "The title is longer than 60 characters and will probably be truncated in search results.",
     "Shorten it and put the important words first."),
    ("title_too_short", "Title too short", "low", "content",
     "The title is shorter than 15 characters and likely not descriptive enough.",
     "Expand it with the page's main topic."),
    ("title_duplicate", "Duplicate title", "medium", "content",
     "Other indexable pages use exactly the same title, making them hard to tell apart.",
     "Write a unique title for every indexable page."),
    ("description_missing", "Missing meta description", "medium", "content",
     "The page has no meta description, so search engines generate a snippet themselves.",
     "Add a unique summary of roughly 70-160 characters."),
    ("description_multiple", "Multiple meta descriptions", "low", "content",
     "More than one meta description tag was found.", "Keep one."),
    ("description_too_long", "Meta description too long", "low", "content",
     "The description is longer than 160 characters and will probably be truncated.",
     "Shorten it to the key message."),
    ("description_too_short", "Meta description too short", "low", "content",
     "The description is shorter than 50 characters.", "Expand it to describe the page."),
    ("description_duplicate", "Duplicate meta description", "low", "content",
     "Other indexable pages use exactly the same meta description.",
     "Write a unique description per page."),
    ("h1_missing", "Missing H1", "medium", "content",
     "The page has no <h1> heading.", "Add one H1 that states the page topic."),
    ("h1_multiple", "Multiple H1 headings", "low", "content",
     "The page has more than one <h1>.", "Prefer a single H1 and use H2-H6 for sections."),
    ("h1_duplicate", "Duplicate H1", "low", "content",
     "Other indexable pages use the same H1.", "Give each page a distinct H1."),
    ("heading_skipped", "Skipped heading level", "low", "content",
     "The heading outline jumps a level (for example H2 to H4).",
     "Keep heading levels sequential."),
    ("thin_content", "Thin content", "medium", "content",
     "The indexable page has fewer than 200 words of main content.",
     "Expand the page with useful information, merge it into another page, or noindex it."),
    ("duplicate_content", "Duplicate content", "high", "content",
     "Another indexable page has identical main content and no canonical consolidates them.",
     "Consolidate the pages with a 301 redirect or canonical tag, or differentiate the content."),
    ("near_duplicate_content", "Near-duplicate content", "medium", "content",
     "Another indexable page has almost the same main content (SimHash distance of 3 bits or fewer).",
     "Differentiate the pages or consolidate them."),
    ("lang_missing", "Missing lang attribute", "low", "international",
     "The <html> element has no lang attribute.", "Add e.g. <html lang=\"en\">."),
    # --- URL structure -----------------------------------------------------------------------
    ("url_too_long", "URL too long", "low", "url",
     "The URL is longer than 115 characters.", "Use shorter, descriptive paths."),
    ("url_uppercase", "URL contains uppercase letters", "low", "url",
     "URLs are case-sensitive; mixed case invites duplicates.", "Use lowercase paths and redirect variants."),
    ("url_underscores", "URL contains underscores", "low", "url",
     "Hyphens are the recommended word separator.", "Use hyphens in new URLs."),
    ("url_many_params", "URL has many query parameters", "low", "url",
     "The URL has three or more query parameters, a common source of duplicate content.",
     "Reduce parameters or canonicalise to a clean URL."),
    ("url_non_ascii", "URL contains non-ASCII or encoded characters", "low", "url",
     "Special characters can be mangled when URLs are shared.", "Prefer plain ASCII paths where practical."),
    ("url_double_slash", "URL path contains a double slash", "low", "url",
     "A double slash in the path usually indicates a link-building bug.", "Fix the links that generate it."),
    # --- security ----------------------------------------------------------------------------
    ("not_https", "Page served over HTTP", "high", "security",
     "The page is not served over HTTPS.", "Install a TLS certificate and redirect HTTP to HTTPS."),
    ("mixed_content", "Mixed content", "high", "security",
     "The HTTPS page loads resources over insecure HTTP; browsers block or warn about them.",
     "Load every resource over HTTPS."),
    ("insecure_form", "Form submits to HTTP", "high", "security",
     "A form on this HTTPS page posts to an insecure HTTP URL.", "Use an HTTPS form action."),
    ("https_not_enforced", "HTTP version does not redirect to HTTPS", "high", "security",
     "The http:// version of the site answers without redirecting to https://.",
     "Add a site-wide 301 redirect from HTTP to HTTPS.", "site"),
    ("host_variants", "www and non-www both serve content", "medium", "indexability",
     "Both host variants return 200 without redirecting, creating a duplicate copy of the site.",
     "301-redirect one variant to the other.", "site"),
    ("hsts_missing", "No HSTS header", "low", "security",
     "The HTTPS start page does not send Strict-Transport-Security.",
     "Send a Strict-Transport-Security header once HTTPS works everywhere.", "site"),
    # --- images ------------------------------------------------------------------------------
    ("img_alt_missing", "Images without alt attribute", "medium", "images",
     "Some images have no alt attribute, which hurts accessibility and image search.",
     "Add descriptive alt text (use alt=\"\" only for decorative images)."),
    ("img_no_dimensions", "Images without width and height", "low", "images",
     "Images lacking explicit dimensions cause layout shift (CLS).",
     "Set width and height attributes."),
    ("img_large", "Large image files", "medium", "images",
     "Some images are larger than 300 KB.", "Compress them, resize to display size and use WebP/AVIF."),
    ("img_legacy_format", "Images in legacy formats only", "low", "images",
     "The page uses only JPEG/PNG/GIF images; modern formats are much smaller.",
     "Serve WebP or AVIF with a fallback."),
    # --- mobile / html -----------------------------------------------------------------------
    ("viewport_missing", "Missing viewport meta tag", "high", "mobile",
     "Without a viewport tag the page renders as a zoomed-out desktop page on phones.",
     "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">."),
    ("viewport_not_responsive", "Viewport is not mobile friendly", "medium", "mobile",
     "The viewport tag does not use width=device-width (for example a fixed pixel width), so phones show a zoomed-out desktop layout.",
     "Use <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">."),
    ("viewport_zoom_disabled", "Viewport disables zooming", "low", "mobile",
     "The viewport is responsive (width=device-width) but blocks pinch-zoom with user-scalable=no/0 or maximum-scale=1. "
     "This is an accessibility problem, not a mobile-layout one.",
     "Remove user-scalable=no/0 and maximum-scale=1 from the viewport tag."),
    ("doctype_missing", "Missing HTML doctype", "low", "html",
     "The document does not start with <!DOCTYPE html>, triggering quirks mode.",
     "Add the doctype as the first line."),
    ("html_structure", "Invalid document structure", "low", "html",
     "The document contains more than one <head> or <body> element.", "Fix the template so each appears once."),
    ("duplicate_ids", "Duplicate element IDs", "low", "html",
     "Several elements share the same id attribute.", "Make IDs unique."),
    ("charset_missing", "Character encoding not declared", "low", "html",
     "Neither the HTTP header nor a meta tag declares the character set.",
     "Add <meta charset=\"utf-8\">."),
    ("render_blocking", "Many render-blocking scripts", "low", "performance",
     "More than three synchronous scripts in <head> delay first paint.",
     "Add defer/async or move scripts to the end of <body>."),
    ("favicon_missing", "No favicon declared", "low", "html",
     "The start page declares no icon link.", "Add <link rel=\"icon\" href=\"/favicon.ico\">.", "site"),
    # --- social ------------------------------------------------------------------------------
    ("og_missing", "Missing Open Graph tags", "low", "social",
     "The page has no og:title / og:description / og:image tags, so shared links look poor.",
     "Add Open Graph tags."),
    ("og_incomplete", "Incomplete Open Graph tags", "low", "social",
     "Some of og:title, og:description, og:image or og:url are missing.", "Add the missing tags."),
    ("twitter_card_missing", "Missing Twitter card", "low", "social",
     "No twitter:card tag was found (X falls back to Open Graph when present).",
     "Add <meta name=\"twitter:card\" content=\"summary_large_image\">."),
    # --- structured data ---------------------------------------------------------------------
    ("schema_invalid_json", "Invalid JSON-LD", "high", "structured_data",
     "A JSON-LD block cannot be parsed, so search engines ignore it.", "Fix the JSON syntax error shown."),
    ("schema_missing_required", "Structured data missing required properties", "medium", "structured_data",
     "A structured data item lacks properties that Google's documentation lists as required for the search feature the type "
     "relates to (for example Product snippet or Event). Types without such a feature, like Organization or WebPage, are never "
     "flagged here. Fixing this does not by itself make the page eligible for a rich result.",
     "Add the properties listed in the details where the information exists on the page."),
    ("schema_missing_recommended", "Structured data missing recommended properties", "low", "structured_data",
     "An item of a type whose search appearance depends on extra details (for example Product, Event or Article) lacks "
     "properties Google recommends. Optional: add them only where the information exists.", "Add them where the information exists."),
    ("schema_structure", "Structured data structural problem", "medium", "structured_data",
     "A JSON-LD item has no @type, a wrong @context or a malformed value.", "Correct the markup."),
    ("schema_none", "No structured data", "low", "structured_data",
     "The page has no JSON-LD, Microdata or RDFa.", "Add schema.org markup that matches the page type, where one fits."),
    # --- hreflang ----------------------------------------------------------------------------
    ("hreflang_invalid", "Invalid hreflang value", "high", "international",
     "An hreflang value is not a valid language (ISO 639-1) with optional region (ISO 3166-1).",
     "Use values such as en, en-GB or x-default."),
    ("hreflang_no_return", "Missing hreflang return link", "medium", "international",
     "This page references an alternate that does not link back. Annotations must be reciprocal.",
     "Add the matching hreflang link on the alternate page."),
    ("hreflang_no_self", "Missing self-referencing hreflang", "low", "international",
     "The page lists alternates but not itself.", "Add an hreflang entry for the page's own URL."),
    ("hreflang_no_x_default", "Missing x-default hreflang", "low", "international",
     "No x-default alternate is declared for users whose language does not match.", "Add hreflang=\"x-default\"."),
    ("hreflang_broken", "hreflang points to a non-indexable URL", "high", "international",
     "An alternate URL redirects, errors, or is noindex/canonicalised elsewhere.",
     "Point hreflang at indexable 200 URLs only."),
    ("hreflang_conflict", "Conflicting hreflang entries", "medium", "international",
     "The same language code points to several URLs.", "Use one URL per language/region."),
    ("hreflang_lang_mismatch", "html lang differs from hreflang", "low", "international",
     "The page's lang attribute does not match its own hreflang language.", "Align the two values."),
    ("intl_duplicate", "Duplicate pages across language versions", "medium", "international",
     "Pages in different language sections have the same content and are not connected with hreflang.",
     "Translate the content or connect the versions with hreflang."),
    # --- sitemaps ----------------------------------------------------------------------------
    ("sitemap_missing", "No XML sitemap found", "medium", "sitemap",
     "No sitemap was declared in robots.txt or found at /sitemap.xml.",
     "Generate a sitemap (Sitemap Manager can do it) and reference it in robots.txt.", "site"),
    ("sitemap_invalid", "XML sitemap has errors", "high", "sitemap",
     "A sitemap could not be fetched or violates the sitemap protocol.", "Fix the errors listed.", "site"),
    ("sitemap_not_in_robots", "Sitemap not referenced in robots.txt", "low", "sitemap",
     "A sitemap exists but robots.txt has no Sitemap: line.", "Add 'Sitemap: <url>' to robots.txt.", "site"),
    ("sitemap_non_indexable", "Non-indexable URL in sitemap", "high", "sitemap",
     "The sitemap lists a URL that redirects, errors, is noindex, blocked or canonicalised elsewhere.",
     "List only indexable canonical 200 URLs in the sitemap."),
    ("not_in_sitemap", "Indexable page missing from sitemap", "low", "sitemap",
     "The page is indexable but is not listed in any sitemap.", "Add it to the sitemap."),
]

# --- Stage 5 technical findings ----------------------------------------------------------------
# Listed as findings only: they never change the legacy page score or Site Health v2 (see STAGE5_RULES),
# so scores stay comparable with crawls made before these checks existed.
_STAGE5 = [
    ("link_to_non_indexable", "Internal links to non-indexable pages", "low", "links",
     "This page links to internal pages that answer 200 but ask not to be indexed (noindex) or name another URL as canonical. "
     "Fine for deliberate links (for example to a login or archive page).",
     "Link to the indexable version of the page where one exists, or confirm the target is meant to stay out of search."),
    ("noindex_canonical_conflict", "noindex combined with a canonical to another URL", "medium", "indexability",
     "The page asks not to be indexed and also names a different URL as canonical. The two signals disagree about what should happen.",
     "Choose one signal: keep the canonical if the page duplicates the target, or keep noindex and a self-referencing canonical."),
    ("meta_nofollow", "Page asks search engines not to follow its links", "low", "indexability",
     "A robots meta tag or X-Robots-Tag header contains nofollow (or none), so links on this page are not followed.",
     "Remove nofollow unless the page's links should deliberately be ignored."),
    ("canonical_not_crawled", "Canonical target was not crawled", "low", "indexability",
     "The canonical URL is on this site but the crawl did not reach it (outside the crawl scope, excluded, or beyond the page limit), "
     "so its status could not be checked.",
     "Open the canonical URL and confirm it answers 200 and is indexable, or widen the crawl scope."),
    ("canonical_other_host", "Canonical points to another host", "low", "indexability",
     "The canonical URL is on a different host (another domain, or the www / non-www variant). "
     "Deliberate for syndicated content; otherwise it hands the page's signals to that host.",
     "Confirm the other host is intended. If not, point the canonical at this host's URL."),
    ("sitemap_url_not_crawled", "Sitemap URLs the crawl did not reach", "low", "sitemap",
     "The sitemap lists URLs that this crawl did not reach through links or the sitemap (for example because they are outside the "
     "crawl scope or excluded). Their status is unknown.",
     "Check that the URLs still exist and belong in the sitemap, or widen the crawl scope.", "site"),
    ("link_wrong_origin", "Internal links to another protocol or host variant", "low", "links",
     "This page links to the site's own pages on a different protocol or host variant than the main one (for example http:// "
     "instead of https://, or www instead of non-www). Each such link depends on a redirect or reaches a duplicate copy.",
     "Change the links to use the site's main protocol and host."),
    ("redirect_https_to_http", "Redirect from HTTPS to HTTP", "medium", "security",
     "An HTTPS URL redirects to an insecure HTTP address on the way to its destination.",
     "Point the redirect at the HTTPS version of the destination."),
    ("redirect_other_host", "Internal URL redirects to another host", "low", "redirects",
     "A URL on this site redirects to a different domain. Fine when deliberate (for example a booking or shop platform); "
     "otherwise visitors and links leave the site.",
     "Confirm the destination is intended. Update internal links to point at it directly, or restore the page on this site."),
    ("important_page_weak_links", "Page with search visibility but few internal links", "medium", "architecture",
     "Search Console shows this page among the site's most visible pages, yet two or fewer crawled pages link to it.",
     "Add contextual links to it from related pages, hub pages or navigation."),
    ("search_page_not_crawled", "Pages with search impressions the crawl did not find", "low", "architecture",
     "Search Console reports impressions for these URLs, but the crawl did not reach them through links or the sitemap. "
     "They may be orphaned, removed, or outside the crawl scope.",
     "Open each URL: link to it from relevant pages if it should exist, or redirect or remove it if it is obsolete.", "site"),
    ("url_variant_duplicate", "Same page at URLs differing only by slash or letter case", "medium", "url",
     "Two indexable URLs differ only by a trailing slash or by upper/lower case, and both answer 200 without a canonical "
     "pointing at the other.",
     "Choose one form, 301-redirect the other to it and use the chosen form in internal links."),
    ("url_slash_inconsistent", "Mixed trailing-slash convention", "low", "url",
     "Most page URLs use one trailing-slash style but some use the other, which makes duplicate URLs and redirects more likely.",
     "Use one style for every page URL and redirect the other form.", "site"),
    ("microdata_missing_required", "Microdata missing required properties", "medium", "structured_data",
     "A Microdata item lacks properties that Google's documentation lists as required for the search feature its type relates to. "
     "Fixing this does not by itself make the page eligible for a rich result.",
     "Add the listed itemprop properties where the information exists on the page."),
    ("schema_conflicting_entities", "Conflicting structured data entities", "low", "structured_data",
     "The page's structured data describes the same entity in contradictory ways (one @id with different types or names, "
     "several FAQPage items, or several organisations with different names), so search engines may ignore or misread it.",
     "Merge the duplicate entities into one, or give genuinely different entities distinct @id values."),
    ("hreflang_canonical_conflict", "hreflang on a page canonicalised elsewhere", "medium", "international",
     "The page declares hreflang alternates but names a different URL as canonical. Search engines generally use hreflang only "
     "on canonical pages, so these annotations are likely to be ignored.",
     "Put the hreflang annotations on the canonical URL, or make this page's canonical self-referencing if it is a real "
     "language or region version."),
    ("js_dependent_content", "Content appears to depend on JavaScript", "medium", "rendering",
     "The HTML the server returned looks like a JavaScript shell (an empty app container, or almost no text and many scripts). "
     "Search engines that render JavaScript may still see the content, but rendering can be delayed or fail, and other crawlers "
     "and tools see an empty page. This crawl did not render JavaScript, so the final content was not checked.",
     "Check the page with a rendering tool (for example the URL Inspection tool in Search Console). If important text, links or "
     "metadata are added by scripts, consider server-side rendering or pre-rendering."),
    ("render_only_content", "Content or links appear only after rendering", "medium", "rendering",
     "Comparing the served HTML with the page after JavaScript ran shows substantial text, links or metadata that exist only "
     "after rendering.",
     "Include important text, links, titles and canonical tags in the HTML the server returns."),
    ("render_changes_signals", "JavaScript changes indexing signals", "medium", "rendering",
     "The title, meta description, canonical, robots meta tag or H1 in the served HTML differs from the value after JavaScript ran, "
     "so crawlers that do and do not render see different instructions.",
     "Serve the final value in the HTML and stop scripts from changing it."),
    ("heading_empty", "Empty headings", "low", "content",
     "The page has heading elements (H1-H6) with no text, which gives screen readers and search engines an empty outline entry.",
     "Add text to the headings or change them to ordinary elements if they are only used for styling."),
    ("pagination_link_broken", "Pagination link points to an error or redirect", "medium", "indexability",
     "A rel=\"next\" or rel=\"prev\" link points to a URL that returned an error or redirects, so the paginated series is broken.",
     "Point the pagination links at the final 200 URLs of the neighbouring pages."),
]
_R += _STAGE5
STAGE5_RULES = frozenset(r[0] for r in _STAGE5)

RULES: dict[str, Rule] = {r[0]: Rule(*r) for r in _R}
CATEGORIES = sorted({r.category for r in RULES.values()})


def rule_dict(rule_id: str) -> dict:
    r = RULES[rule_id]
    return {"id": r.id, "title": r.title, "severity": r.severity, "category": r.category,
            "description": r.description, "fix": r.fix, "scope": r.scope}


# ----------------------------------------------------------------------------- Site Health v2 tiers
# Used only by Site Health v2 (audit/site_health.py). Severities and the v1 penalties above are unchanged.
TIER_LABELS = {"error": "Error", "warning": "Warning", "notice": "Notice", "not_verified": "Not verified"}
# Informational findings: listed, never deducted (usually deliberate, optional, or measured better elsewhere).
NOTICE_RULES = frozenset({
    "blocked_by_robots", "canonicalised", "noindex", "not_in_sitemap", "deep_page", "single_inlink",
    "url_too_long", "url_uppercase", "url_underscores", "url_many_params", "url_non_ascii", "url_double_slash",
    "img_legacy_format", "schema_none", "schema_missing_recommended", "og_missing", "og_incomplete", "twitter_card_missing",
    "favicon_missing", "hreflang_no_x_default", "title_too_long", "description_too_long", "heading_skipped", "duplicate_ids",
    "render_blocking",
})
# Findings the crawler could not confirm (the URL could not be checked): never deducted, never counted as checked.
NOT_VERIFIED_RULES = frozenset({"fetch_error", "page_unverified", "page_access_restricted", "link_unverified"})


def tier_of(rule_id: str) -> str:
    if rule_id in NOT_VERIFIED_RULES:
        return "not_verified"
    if rule_id in NOTICE_RULES or rule_id in STAGE5_RULES:  # Stage 5 findings: listed, never deducted
        return "notice"
    return "error" if RULES[rule_id].severity in ("critical", "high") else "warning"
