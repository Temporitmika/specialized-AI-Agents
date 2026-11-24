# Guide

How to interpret Yandex Webmaster diagnostic issues and reasons for removing pages from search, explain the harm and choose a fix. The guide also covers the use of numbers and the wording of the report.

## General rules

**Source of facts.** Copy URLs, issue type and reason identifiers, response codes and raw series values verbatim from the run data in `data.json`. Every claim in the report must follow from that run. Describe gaps in terms of the data available.

**Calculations.** Calculate the following wherever the explanation of a change requires it: the difference between the start and end of the window, the number of distinct URLs, groups of `REMOVED_FROM_SEARCH` events by `reason`, and a reason’s share of removals. Count a URL with repeated events once. Count addresses with and without a trailing slash separately if both occur in the data. Use only figures supported by the data.

**External explanations.** The run cannot verify seasonality, algorithm updates, competitors’ actions or work on the site. Omit these explanations, including speculation.

**Severity.** Use the API response’s `severity` field. Keep a FATAL finding at that level even if it affects a single page. Do not soften it with qualifications. Do not promote findings to a higher level either.

**Supporting examples.** Use URLs from the data block that supplies evidence for the issue. Take crawl response codes from crawled page samples, internal 404s from broken link samples, sitemap errors from the Sitemap block and search removals from search events. Every URL in the report must occur in the run. If a type has no examples, omit its examples line and keep the finding at its assigned level.

**Scope.** Take the number of affected URLs from the run. For a site-wide issue such as availability, DNS, certificate, mirror or region, enter “entire site” in the scope column.

**Order within a severity level.** Sort findings by the number of affected URLs, largest first. Put site-wide issues first in a tie.

**One action per finding or removal reason.** Name the place to edit, such as a server file, template tag, web server rule, page content or section of the Webmaster interface. “Remove `Disallow: /catalog` from `/robots.txt`” gives a concrete instruction. “Configure indexing” does not. Leave out menus of alternatives, effort estimates and discussions of priority.

**Data gaps.** Name a block that could not be collected in the header and in the section that would have used it. A missing block leaves the issue unassessed.

**Disabled types.** An issue listed in `diagnostics.skip` is excluded from the diagnostic findings in the export. Omit it from the report, including caveats.

## Metrics and numbers

Metrics describe the state of the site in “Indexing and traffic”. They do not receive a severity or become findings.

**What qualifies as a trend.** Look for a pattern that holds for several consecutive days. Omit a single day that stands out from the series. A query with only single-digit impressions over the window does not establish a trend regardless of its relative change.

**Numerical evidence.** Support each assessment of a change with the absolute values at the beginning and end of the window. The reader must be able to verify the assessment from these numbers.

**Vocabulary.** Use growth, decline or fluctuation. Stronger words such as “collapse”, “slump” or “surge” require a severalfold difference in the series and the figures that establish it. Omit unsupported judgments such as “alarming trend” or “weak performance”.

**Gap between downloaded pages and pages in search.** The downloaded count is higher because it includes redirects, utility URLs and pages excluded from indexing. The gap alone does not indicate a problem. If it widens while crawling continues (2xx responses hold steady) and pages leave search, examine search events. Draw on diagnostics only when an issue explains the same cause, such as `DISALLOWED_IN_ROBOTS` with `ROBOTS_HOST_ERROR`, or 4xx/5xx errors with `HTTP_ERROR`.

**Pages leaving search.** Read the cause from the `reason` field of each `REMOVED_FROM_SEARCH` event. Count distinct URLs per reason. Use the harm and action in the corresponding entry under “Reasons for removal from search”. For an unlisted reason, use the API wording and the action “investigate the excluded URLs in the Webmaster interface”.

A severalfold decline or increase in pages in search requires an account of the leading reason. Connect the pages-in-search series, events in the window, crawl codes for the same URLs and pages that remain in the search samples. Read the event date from `event_date` and redirect destination from `target_url`. Include the action from the reason entry in “What to do” when the change is severalfold or when only single-digit page counts remain in search despite double-digit crawl counts. Keep the reason in the analysis of search. Do not assign it a diagnostic `severity`.

**Site Quality Index (SQI).** Yandex updates its estimate infrequently and in steps. Give its value in the header. A single SQI value does not support a conclusion about site quality. Do not attribute changes in SQI to another metric.

**CTR and position.** Calculate CTR from clicks and impressions in the same window. Average position aggregates the site’s queries. A change in query mix can move it by itself. Do not attribute a change in average position to work on individual pages.

## Diagnostic issue types

Entries follow the API severity groups in report order. The original entry titles are in Russian. The API supplies the type identifier. Match the entry to the meaning of the issue. Identifiers are assigned during development of `seo_webmaster.py`, where they are checked against the API reference.

### Fatal (FATAL)

**CONNECT_FAILED · Server does not respond**
Harm — The crawler cannot retrieve content and stops crawling. Pages fall out of the index over several crawls, starting with infrequently visited pages.
Fix — Restore the web server, check that port 443 is reachable from outside and review firewall rules. Use server logs to identify the cause of the outage.

**DNS_ERROR · DNS error**
Harm — The hostname does not resolve to an IP address. The crawler cannot reach the server and the site appears to search to have disappeared.
Fix — Check domain delegation and A records at the registrar, restore the authoritative name servers and renew the domain if its registration has expired.

**DISALLOWED_IN_ROBOTS · Site blocked by robots.txt**
Harm — A directive forbids crawling and the entire site leaves search results.
Fix — Remove `Disallow: /` from `/robots.txt` and retain restrictions only on utility paths.

**MAIN_PAGE_ERROR · Homepage returns an error**
Harm — The homepage is the crawl entry point and carries most of the site’s link weight. When it is unavailable, crawling of internal sections stops and the whole site’s standing suffers.
Fix — Use server logs to diagnose the error and restore a 200 response on the homepage. If its address has changed, set up a 301 redirect to the new homepage.

**THREATS · Security threats**
Harm — Malicious code has been detected on pages. Yandex marks the site with a warning in search results, stopping visitors before they enter.
Fix — Find and remove the injected code, change the hosting and control panel passwords, and patch the vulnerability in the site software. After cleanup, request a review in the Webmaster interface.

### Critical (CRITICAL)

**SSL certificate error**
Harm — The browser warns users before loading the page and visitors turn back. The crawler stops retrieving content over HTTPS.
Fix — Renew or reinstall the certificate, supply the intermediate certificate chain and set up automatic renewal well before expiry.

**4xx errors on pages**
Harm — The page leaves the index, internal and external links to it lose their weight and visitors reach a dead end.
Fix — Restore a 200 response or redirect the URL with a 301 to a relevant replacement. Remove links to deleted URLs from templates and the sitemap.

**5xx errors on pages**
Harm — The crawler treats the response as a temporary failure and crawls less often. Prolonged errors cause pages to leave search results.
Fix — Use server logs to identify and correct the cause, such as memory exhaustion, a database query timeout or a failing request handler.

**Slow server response**
Harm — The crawler covers fewer pages per visit. New and updated pages enter the index later.
Fix — Cache responses on the server, investigate slow database queries and move expensive operations out of request handling.

**Insignificant CGI parameters**
Harm — Sort, tracking and session parameters produce copies of the same page. Their link weight is split and crawling duplicates consumes crawl budget.
Fix — List insignificant parameters in a `Clean-param` directive in `/robots.txt` and set an absolute canonical URL without parameters on the pages.

### Possible issues (POSSIBLE_PROBLEM)

**Missing or invalid robots.txt**
Harm — Without the file, the crawler spends its budget on utility sections and the shopping cart. A faulty directive can block a section intended for search.
Fix — Serve `/robots.txt` with status 200, remove `Disallow` from paths intended for search and add a `Sitemap:` line with the absolute sitemap URL.

**Missing or invalid Sitemap**
Harm — Without a sitemap, new pages are discovered only through internal links and with a delay. Broken URLs and redirects in the sitemap reduce the crawler’s confidence in the list.
Fix — Serve valid XML at the URL listed in `robots.txt`, keep only final URLs that return 200 and update the sitemap when publishing pages.

**Duplicate pages**
Harm — Pages with the same content compete with each other. The search engine keeps one in the results and may choose different copies for different queries.
Fix — Consolidate duplicates under one URL with a 301 redirect or canonical. Rewrite pages that serve different purposes to answer distinct queries.

**Missing title**
Harm — The search engine assembles the result title from arbitrary text on the page, obscuring the page’s subject in search.
Fix — Set a unique title in the template and put the page’s main subject in the first few words.

**Missing description**
Harm — The snippet is built from an arbitrary passage. Readers cannot tell how the page differs from adjacent results.
Fix — Generate a description from page data in the template. Use a complete sentence that names the page’s subject.

**Primary mirror does not use HTTPS**
Harm — The same content is available over two protocols, splitting link weight between copies. The HTTP version appears in results with an insecure connection warning.
Fix — Configure server-side 301 redirects from HTTP to HTTPS for all URLs and designate the HTTPS mirror as primary in Webmaster.

**Soft 404**
Harm — Missing URLs return 200. Empty pages accumulate in the index and consume crawl budget.
Fix — Return 404 for missing URLs and put links to site sections on the error page.

**Affiliated sites in search results**
Harm — Yandex considers several sites to have the same owner and keeps only one for a given query. The others lose all impressions for it.
Fix — Differentiate the sites’ content, contact details and product ranges, or consolidate the sites and redirect the secondary ones to the primary site with a 301.

**Metrica tag missing**
Harm — Without visitor behavior data, some signals Yandex uses to assess pages are unavailable.
Fix — Add the tag code to the template for all pages and link its ID to the site in Webmaster.
*This type can carry POSSIBLE_PROBLEM or RECOMMENDATION depending on its state. Use the API response’s level.*

**Missing favicon**
Harm — A placeholder appears in search results and the browser tab, making the snippet harder to recognize.
Fix — Put the icon file in the site root and reference it with `<link rel="icon">` in the template.
*This type can carry POSSIBLE_PROBLEM or RECOMMENDATION depending on its state. Use the API response’s level.*

**Video unavailable for indexing**
Harm — The video does not appear in Yandex video search, costing the page a source of visits.
Fix — Allow the crawler to access video pages and add `VideoObject` markup with the file URL, thumbnail and duration.

### Recommendations (RECOMMENDATION)

**Site region unspecified**
Harm — Without a region, the site does not rank in regional results for location-specific queries.
Fix — Set the region in Webmaster and confirm it with an address and phone number on the contact page.

**Site absent from the Yandex Business Directory**
Harm — The organization does not appear on maps or in regional answers and loses visits for queries that specify a location.
Fix — Create an organization listing in the Yandex Business Directory, add the address, phone number and opening hours, and link the listing to the site.

**No mobile version**
Harm — On a phone, the page renders at desktop width. Mobile usability affects ranking in mobile results.
Fix — Add a viewport meta tag with `width=device-width, initial-scale=1` in `<head>` and adapt the layout to a responsive grid.

### Issue types missing from the guide

Yandex changes its list of types. For an unlisted type, use the description from the API and the level from `severity`. Describe only harm that follows from that description. Derive the action from it or use “investigate the issue in the Webmaster interface” if it offers no action. Include the finding even if it has no entry here.

## Reasons for removal from search

These entries describe reasons for `REMOVED_FROM_SEARCH` events. The identifier comes from `reason`. Use the harm and action in the entry. Keep removal reasons out of “Findings” and leave them without a severity.

**LOW_QUALITY · Low value or low demand**
Harm — The algorithm leaves the page out of results because it lacks content, is a duplicate or fails to answer queries. Yandex does not regard this as a site penalty. The crawler still visits the page.
Fix — Rework the excluded URLs so that the text visible to the crawler answers the user’s query, or exclude utility and empty pages from search with `noindex` or `Disallow`.

**REDIRECT_NOTSEARCHABLE · Redirect, destination belongs in search**
Harm — The source URL leaves the results. The redirect destination should be indexed.
Fix — Check whether the destination in `target_url` is in search. If it is missing, investigate its removal reason.

**HTTP_ERROR · HTTP error during crawling**
Harm — The crawler cannot retrieve the content and the page leaves search.
Fix — Restore status 200 at the excluded URLs or remove internal links to them.

**HOST_ERROR · Server unavailable**
Harm — The crawler cannot connect to the site and pages leave search.
Fix — Check that the server is reachable externally and that the Yandex crawler is allowed to connect.

**ROBOTS_HOST_ERROR · Site blocked by robots.txt**
Harm — A directive blocks crawling of the site and pages leave search results.
Fix — Remove `Disallow: /` from `/robots.txt`.

**ROBOTS_URL_ERROR · Page blocked by robots.txt**
Harm — The URL cannot be crawled and the page cannot enter search.
Fix — Remove the `Disallow` restriction on the excluded paths in `/robots.txt`.

**NO_INDEX · noindex restriction**
Harm — A meta tag or HTTP header keeps the page out of the index.
Fix — Remove `noindex` from the meta tag or HTTP header of pages intended for search.

**NOT_CANONICAL · Noncanonical URL**
Harm — The page is indexed under the other URL specified by `rel=canonical`.
Fix — Correct or remove `rel=canonical` on the excluded URLs if the canonical address is wrong.

**DUPLICATE · Duplicate**
Harm — The page repeats one already present in search and leaves the results.
Fix — Consolidate duplicates at a single URL with a 301 or canonical.

**NOTHING_FOUND · Page unknown to the crawler**
Harm — The URL was unavailable for a long time or is unknown to the crawler.
Fix — Allow crawling and verify that the page returns 200. The agent does not submit URLs for recrawling.

**NOT_MAIN_MIRROR · Secondary mirror**
Harm — The page belongs to a secondary site address and is excluded from search.
Fix — Set the intended address as the primary mirror in Webmaster.

**PARSER_ERROR · Content could not be retrieved**
Harm — The crawler cannot parse the page, so it cannot enter search.
Fix — Remove HTML elements that prevent access to the content and serve it with status 200.

**CLEAN_PARAMS · Clean-param applied**
Harm — A `Clean-param` directive in `robots.txt` causes the URL to be discarded.
Fix — Adjust `Clean-param` in `/robots.txt` if the excluded URL should be in search.

**OTHER · No current data**
Harm — The crawler has no recent data about the page.
Fix — Investigate the excluded URLs in the Webmaster interface.

### Removal reasons missing from the guide

Yandex changes its list of reasons. For an unlisted reason, use the wording in the run data. Limit the description of harm to what that wording supports. Use the action “investigate the excluded URLs in the Webmaster interface”. Include the reason in the search analysis even when it has no entry here.

## Writing rules

**Length.** Use 1–3 paragraphs after the indexing table to discuss search trends and 1–2 paragraphs to analyze each finding. The report should read as a coherent account over a few pages.

**URL lists.** Include up to 5 URLs per finding or removal reason. Give the remaining count and refer to `data.json` for the rest.

**“What to do”.** Start with actions for removal reasons that explain movement in the search series. Follow with diagnostic findings in API severity order, largest scope first within each level. Give the action and reason identifier for search, the action and API type for each finding. Repeat the exact action wording from the analysis.

**Tone.** Use impersonal language without addressing the reader. Write numbers as digits. Limit bold emphasis to 1–2 items per section.

**Avoid** introductions or announcements (“in this section”, “let us look more closely”), conclusions that restate the report, rhetorical oppositions (“the issue is not X but Y”), mechanical transitions (“in addition”, “moreover”, “nevertheless”, “at the same time”), stock phrases (“it is important to note”, “it is worth noting”, “constitutes”), and judgments of significance (“critically important”, “major shift”) beyond the level supplied by the API.
