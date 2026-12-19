# AI Keyword Research: setup

Research is for **Chicago, Illinois (English)**. Search volume, competition and top-of-page bids come only from the
Google Ads API (free with your own Google Ads account). When Google returns no number the app shows "Not available", never 0.

## Google Ads (connected from the app, no `.env` needed)

1. In Google Cloud, use the **same project** as your Search Console OAuth client:
   - enable the **Google Ads API**;
   - on the OAuth consent screen add the scope `https://www.googleapis.com/auth/adwords`;
   - while the app is in **Testing**, add your Gmail address as a test user (Google then expires the connection after
     7 days: click *Connect Google Ads* again when the app says so);
   - have API access approved for the project: **Explorer** first; if keyword ideas are refused, apply for **Basic**.
2. The redirect URI stays the Search Console one: `<SEO_PUBLIC_BASE_URL>/api/gsc/callback`. Do not add another.
3. In the app: **AI Keyword Research → Step 1**, enter the 10-digit **Customer ID** (and the **Manager ID** only if you reach
   the account through a manager account), click **Save**, then **Connect Google Ads**.
4. Click **Test with real data**. It confirms the Chicago location with Google and shows how many keyword ideas came back
   with monthly searches, 12-month history, competition, competition index and low/high top-of-page bids. If Google
   refuses, the reason is shown in plain words.

`GOOGLE_ADS_DEVELOPER_TOKEN` is optional and only sent when set. The older environment variables (`GOOGLE_ADS_CLIENT_ID`,
`..._CLIENT_SECRET`, `..._REFRESH_TOKEN`, `..._CUSTOMER_ID`, `..._LOGIN_CUSTOMER_ID`, `..._API_VERSION`) still work as a
fallback; values saved in the app take precedence. Each account uses only its own connection.

## Google Ads with a service account (alternative to the browser sign-in)

1. In Google Cloud (project with the Google Ads API enabled): IAM & Admin → Service accounts → create one → Keys → Add key →
   JSON. Save the file on the computer that runs QRM, outside the project folder (for example `C:\keys\qrm-google-ads.json`).
2. In Google Ads: Admin → Access and security → add the service account's email (…@….iam.gserviceaccount.com) as a user
   (Read only is enough).
3. In the app (administrator only): AI Keyword Research → Step 1 → *Key file path* → **Save key file**, enter the Customer ID
   (Manager ID only if needed) → **Save**, then **Test with real data**.

Only the path is stored (per account); the key file is never copied, shown or returned. The environment variable
`GOOGLE_ADS_SERVICE_ACCOUNT_FILE` is a server-wide fallback. Order of use: the account's key file, the account's browser
connection, `GOOGLE_ADS_SERVICE_ACCOUNT_FILE`, then the older `GOOGLE_ADS_*` OAuth variables.

If **Test with real data** says the service account "is not a user of any Google Ads account" (Google error `NOT_ADS_USER`),
step 2 is not done yet: the key works, but Google Ads does not know the service account. "Email only" access does not work
for service accounts. Nothing is spent and no campaign is needed: Keyword Planner data is read-only.

## Google Trends

Google's official Trends API is in a closed alpha (apply at https://developers.google.com/search/apis/trends); its request
format is not public, so QRM cannot connect to it, and QRM does not scrape the Google Trends website. The "Google Trends
interest" column therefore shows "Not available". Trend direction (rising, stable, declining, seasonal) is calculated from
the Google Ads 12-month history when Google Ads is connected. Settings → *Keyword research data providers* shows the status.

## What works without Google Ads

Keyword discovery (website, Search Console, autocomplete, search results, competitor pages), intent and type labels, topics,
SEO difficulty (estimate), opportunity score, gap analysis, competitor verification and page comparison, recommendations
and the executive summary. Only monthly searches, 12-month history, trend, competition and bids need Google Ads.

## Search results (SearXNG, free)

Competitor verification and keyword difficulty need search results. In **Settings**, choose SearXNG and enter its URL
(for example `http://localhost:8888`). Docker: add `SEARXNG_SECRET=<long random text>` to `.env` and run
`docker compose -f docker-compose.yml -f docker-compose.searxng.yml up -d --build`, then use `http://searxng:8080`.
Step 1 on the AI Keyword Research page says whether SearXNG answers.

## Also useful

Add an AI provider under AI Providers (reads your website and labels intent; its output is labelled AI), and connect
Search Console. Then crawl your website and click **Start AI Keyword Research**.

Never share `.env` or paste its values into chats or tickets.
