"""One classification of a URL check result, used by the crawler, the analysis, the link tables and re-checks.

Only "broken" (404/410, or a redirect that ends there) and "redirect_loop" are confirmed problems. Timeouts, rate limits,
server errors, connection failures and access restrictions are not proof that a link is broken: they are reported as
"needs verification" categories and are re-checked before the report is written."""
from __future__ import annotations

import re

LABELS = {
    "working": "Working",
    "redirected": "Redirected (works)",
    "broken": "Broken (404/410)",
    "redirect_loop": "Redirect loop",
    "access_restricted": "Access restricted (401/403)",
    "rate_limited": "Rate limited (429)",
    "server_error": "Server error (5xx)",
    "timeout": "Timeout",
    "dns_failure": "DNS failure",
    "connection_failed": "Connection failure",
    "blocked_by_robots": "Blocked by robots.txt",
    "needs_verification": "Needs verification",
    "invalid_url": "Invalid URL",
}
EXPLAIN = {
    "working": "The destination answered 200.",
    "redirected": "The link works but goes through a redirect; link straight to the final URL.",
    "broken": "Confirmed: the destination answered 404 or 410 (checked with GET).",
    "redirect_loop": "Confirmed: the redirects go round in a circle and never reach a page.",
    "access_restricted": "The server refused the crawler (401/403). Browsers may still see the page; open it to check.",
    "rate_limited": "The server asked the crawler to slow down (429). Not evidence that the link is broken.",
    "server_error": "The server answered with an error (5xx) after retries. Possibly temporary; open it to check.",
    "timeout": "No answer in time, even after a slower re-check. Possibly temporary; open it to check.",
    "dns_failure": "The domain name does not resolve. If it persists, the domain is gone.",
    "connection_failed": "The connection could not be made. Possibly temporary; open it to check.",
    "blocked_by_robots": "robots.txt does not allow the crawler to fetch it, so it was not checked.",
    "needs_verification": "The server gave an unusual answer, not a clear 404/410. Open it to check.",
    "invalid_url": "The URL is not a valid public web address.",
}
# The seven verification classes shown to people. Only "broken" counts as a confirmed broken link in the score;
# the redirect loop is a confirmed problem too and is shown as broken (the destination can never be reached).
CLASS_OF = {
    "working": "working", "redirected": "redirected", "broken": "broken", "redirect_loop": "broken",
    "access_restricted": "blocked", "rate_limited": "blocked", "blocked_by_robots": "blocked",
    "timeout": "timeout", "server_error": "server_error",
    "dns_failure": "needs_verification", "connection_failed": "needs_verification", "needs_verification": "needs_verification",
    "invalid_url": "needs_verification",
}
CLASS_LABELS = {"broken": "Broken (verified 404/410)", "redirected": "Redirected", "blocked": "Blocked", "timeout": "Timeout",
                "server_error": "Server error (5xx)", "needs_verification": "Needs verification", "working": "Working"}


def verification_class(category: str | None) -> str | None:
    """The display class of a stored category (None when the link was never checked)."""
    return CLASS_OF.get(category or "") if category else None


CONFIRMED = {"broken", "redirect_loop"}
OK = {"working", "redirected"}
TEMPORARY = {"timeout", "rate_limited", "server_error", "connection_failed", "dns_failure"}
RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}
_DNS = re.compile(r"getaddrinfo|name or service not known|nodename nor servname|no address associated|name resolution|"
                  r"temporary failure in name|does not resolve|\[errno 11001\]|\[errno -2\]|\[errno -3\]", re.I)


def categorize(status: int | None, error: str | None = None, *, final_status: int | None = None, final_error: str | None = None,
               redirect_loop: bool = False, robots_blocked: bool = False) -> str:
    """``status``/``error`` describe the first response; ``final_*`` the end of the redirect chain when it was followed."""
    if robots_blocked:
        return "blocked_by_robots"
    err = (error or "").lower()
    if redirect_loop or "redirect loop" in err or "too many redirects" in err:
        return "redirect_loop"
    if status is not None and 300 <= status < 400:
        if final_status is None and not final_error:
            return "redirected"  # destination not followed here; the caller follows it when it can
        end = categorize(final_status, final_error)
        return "redirected" if end == "working" else end
    if status is None:
        if not err:
            return "needs_verification"
        if err.startswith("blocked") or "invalid url" in err or "unsupported protocol" in err or "invalidurl" in err:
            return "invalid_url"
        if err == "timeout" or "timeout" in err:
            return "timeout"
        if _DNS.search(err):
            return "dns_failure"
        return "connection_failed"
    if 200 <= status < 300:
        return "working"
    if status in (404, 410):
        return "broken"
    if status in (401, 403):
        return "access_restricted"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server_error"
    return "needs_verification"  # 400, 405, 406, 999 …: not a clear "gone"


def is_temporary_page_result(status: int | None, error: str | None) -> bool:
    """A page fetch worth retrying slowly before anything is reported."""
    if status is None:
        e = (error or "").lower()
        return bool(e) and not e.startswith("blocked") and "redirect" not in e
    return status in RETRYABLE_STATUS
