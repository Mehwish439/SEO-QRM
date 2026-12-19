# Google Analytics 4: setup and use

QRM imports your own website's GA4 data (traffic, engagement, key events) through the free **Google Analytics Data API**,
read-only. It shows that data on the Dashboard, in the Page Report (next to Search Console for the same URL) and in the
Growth Plan. No paid analytics service is involved.

## How it fits the existing Google sign-in

GA4 reuses the Google connection the app already has for Search Console:

- **Same OAuth client.** This is the client ID and secret saved in Settings → Integrations → Google Search Console, or set in the environment (see below).
- **Same redirect URI** (`<public base URL>/api/gsc/callback`). Do not add a second one.
- **Same signed, one-time `state` check.** A consent link started by one account cannot be completed by another.
- **One extra scope:** `https://www.googleapis.com/auth/analytics.readonly`. QRM never asks for write access to Analytics.
- **Incremental authorisation.** `include_granted_scopes=true` keeps the permissions the account already gave, such as Search Console. Adding Analytics does not take Search Console away.
- **Per-account tokens.** Each account's GA4 tokens are stored under its own key, encrypted with the instance key (Fernet, the same mechanism as AI provider keys). Tokens are never returned by the API. The client secret is never stored in the database by the GA4 feature, never sent to the browser and never logged.

## 1. Google Cloud configuration (one time, by the administrator)

Use the Google Cloud project that owns the OAuth client you already use for Search Console.

1. **Enable the APIs** (APIs & Services → Library):
   - **Google Analytics Data API**: reports. Required.
   - **Google Analytics Admin API**: lists the properties you can choose from, and reads the property name, time zone and key events. Recommended. Without it, enter the property ID by hand.
2. **OAuth consent screen** (Google Auth Platform → Branding / Audience / Data access):
   - Under Data access, add the scope `.../auth/analytics.readonly`. It is a "sensitive" scope.
   - While the app's publishing status is **Testing**, add every Google account that will connect under **Test users**. In Testing, Google expires refresh tokens after 7 days, so you will need to reconnect weekly.
3. **OAuth client** (type *Web application*):
   - Authorised redirect URI: `<SEO_PUBLIC_BASE_URL>/api/gsc/callback`. This is the existing one; the Settings card shows the exact value.
   - Authorised JavaScript origin: your app's address, for example `https://seo.example.com`.
4. **Production / verification.** To let accounts outside your test users connect, set the consent screen to **In production**. For a sensitive scope Google may require **app verification**: privacy policy, homepage, a demo video of the scope in use, and so on. This application is **not Google-verified**. Verification has to be completed by you, for your own Cloud project, if Google asks for it.

## 2. Environment variables (optional)

The Settings page is the usual place for the OAuth client. The environment is a fallback, using the variable names the app already reads for Google Ads (real environment first, then `backend/.env`):

| Variable | Purpose |
|---|---|
| `GOOGLE_CLIENT_ID` | OAuth client ID, used when none is saved in Settings |
| `GOOGLE_CLIENT_SECRET` | OAuth client secret, server-side only |
| `GOOGLE_REDIRECT_URI` | Overrides the redirect URI. It must still point at this app's `/api/gsc/callback`. Default: `SEO_PUBLIC_BASE_URL` + `/api/gsc/callback` |
| `GOOGLE_ANALYTICS_ENABLED` | `false` turns the GA4 integration off. Default: on |

A client saved in Settings takes precedence over the environment, because a refresh token only works with the client that issued it.

## 3. Connecting a GA4 property

1. Open **Settings → Integrations → Google Analytics 4** and choose **Connect Google Account**.
2. Google opens in a new tab. Sign in with an account that can view the GA4 property, and leave "See and download your Google Analytics data" ticked. You return to the app, and the card says *connected*. If the permission was unticked, the card says so.
3. Under **Property for <site>**, pick the property. If the Admin API is not enabled, open **Enter the property ID by hand** and type the numeric property ID (GA4 → Admin → Property details). A `G-…` measurement ID is not a property ID.
4. QRM runs a real test report with your access before saving the choice. A property you cannot read is refused.
5. Choose **Sync now**.
   - The first sync imports the last 90 days.
   - Later syncs are incremental: they re-read the last 3 synced days, because GA4 keeps processing recent data.
   - **Re-import 90 days** replaces a full window.
   - Re-running a sync never creates duplicate rows.
6. Optional: schedule it under **Monitors & Alerts → GA4 sync** (daily by default). A failed scheduled sync raises an alert.

**Test connection** repeats the access check. **Disconnect** deletes this account's stored GA4 tokens. Imported data and Search Console are not affected. To remove QRM's access from your Google account completely, use myaccount.google.com → Security → Third-party access. That removes the whole grant, Search Console included.

## 4. What is imported and how it is shown

- **Daily rows** for:
  - the overview: users, active users, new users, sessions, engaged sessions, engagement time, views, key events;
  - landing pages, split by default channel group;
  - channels, devices and countries.
- **Date ranges:** 7, 28, 30 or 90 days ending on the last synced day, or a custom range.
- **Users are not added up across days.** One person visiting on two days is one user. For the standard windows QRM stores GA4's own totals. For a custom range, user counts are shown as *Not available* rather than a wrong sum.
- **Key events:** if none are marked in the property, conversions show as *Not available*, not 0.
- **Metrics requested** (GA4 Data API names): `sessions` (required), plus `totalUsers`, `activeUsers`, `newUsers`, `engagedSessions`, `userEngagementDuration`, `screenPageViews`, `keyEvents`, with the dimensions `date`, `landingPage` (path without query string), `sessionDefaultChannelGroup`, `deviceCategory` and `country`.
  - Engagement rate is calculated as engaged sessions ÷ sessions, which is GA4's definition.
  - Average engagement time is calculated as engagement time ÷ active users. The Data API has no `averageEngagementTime` metric.
  - No advertising, e-commerce, cohort or Search Console metrics are requested. Search Console figures come from the Search Console integration.
- **If GA4 refuses an optional metric**, the report is retried without it. The other metrics are kept, and the screen shows one short message plus the list of metrics that loaded. A refused metric shows as *Not available*, never 0.
  - A report with no rows is marked "No data in this period".
  - A report that fails for another reason is marked "Not imported", and the other reports still import.
  - Permission, quota and network errors stop the sync with a clear message.
- **Automatically collected events marked as key events** (for example `first_visit`) are flagged, because they make key-event counts overstate conversions.
- **Page matching** (Page Report):
  - the URL's path only, ignoring host, query string and trailing slash;
  - a case-insensitive match is used only when there is no exact one, and it is reported;
  - when GA4 recorded no landing sessions for the path, the report says so.
- **Growth Plan:** organic traffic with weak engagement, impressions with few clicks, visitors without key events, and growing or declining organic landing pages. Each item lists its evidence and source. A low engagement rate is presented as a reason to look closer, never as proof that the content is poor.
- **AI drafts** (Page Report sections and CTAs) receive GA4 figures labelled with their source. They are told to quote only numbers that are in the data and never to state traffic, conversion or revenue figures.

## Errors you may see

| Message | Meaning |
|---|---|
| *Google Analytics Data API (or Admin API) is not enabled* | Enable it in the Cloud project, wait a few minutes |
| *no access to that GA4 property* | The connected Google account cannot view it |
| *Google no longer accepts the connection* | Access was removed, the password changed, or (Testing mode) the 7-day refresh-token limit passed. Connect again |
| *quota is used up* | GA4 Data API hourly/daily property quota; try later |
