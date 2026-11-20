"""Run the 32 deterministic checks without changing rule thresholds or scope."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from crawler import Page, SiteData, http_url_key, normalize

# Fixed reference sets are not owner-configurable thresholds.
SCHEMA_REQUIRED = {
    "Article": ("headline", "author", "datePublished"),
    "NewsArticle": ("headline", "author", "datePublished"),
    "BlogPosting": ("headline", "author", "datePublished"),
    "Product": ("name", "offers"),
    "Offer": ("price", "priceCurrency"),
    "Organization": ("name", "url"),
    "LocalBusiness": ("name", "address"),
    "Person": ("name",),
    "Event": ("name", "startDate", "location"),
    "Recipe": ("name", "recipeIngredient", "recipeInstructions"),
    "FAQPage": ("mainEntity",),
    "QAPage": ("mainEntity",),
    "BreadcrumbList": ("itemListElement",),
    "WebSite": ("name", "url"),
    "WebPage": ("name",),
    "VideoObject": ("name", "thumbnailUrl", "uploadDate"),
    "JobPosting": ("title", "hiringOrganization", "datePosted"),
    "Service": ("name",),
    "Course": ("name", "provider"),
    "SoftwareApplication": ("name", "applicationCategory"),
    "Review": ("itemReviewed", "reviewRating"),
    "ItemList": ("itemListElement",),
}
KNOWN_SCHEMA_TYPES = set(SCHEMA_REQUIRED) | {
    "CollectionPage",
    "AboutPage",
    "ContactPage",
    "SearchResultsPage",
    "ProfilePage",
    "ImageObject",
    "PostalAddress",
    "ContactPoint",
    "AggregateRating",
    "Rating",
    "SearchAction",
    "ListItem",
    "Book",
    "Movie",
    "Restaurant",
    "Hotel",
    "Store",
    "MedicalOrganization",
    "EducationalOrganization",
    "GovernmentOrganization",
    "OnlineStore",
    "Brand",
    "AudioObject",
    "HowTo",
    "SiteNavigationElement",
}
OG_REQUIRED = ("og:title", "og:description", "og:image", "og:url")
TWITTER_REQUIRED = (
    "twitter:card",
    "twitter:title",
    "twitter:description",
    "twitter:image",
)
LANG_TAG_RE = re.compile(r"[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})*")
VIEWPORT_RE = re.compile(r"width\s*=\s*device-width", re.I)
SCALE_RE = re.compile(r"initial-scale\s*=\s*1(\.0)?", re.I)


@dataclass
class CheckResult:
    """Keep findings separate from applicability and incomplete coverage."""

    status: str  # violation | ok | not_applicable
    findings: list[dict] = field(default_factory=list)
    reason: str | None = None  # not_applicable or incomplete coverage


def violation(findings: list[dict], reason: str | None = None) -> CheckResult:
    """Keep incomplete coverage in reason even when no violation was found."""
    result = CheckResult("violation", findings) if findings else CheckResult("ok")
    result.reason = reason
    return result


def na(reason: str) -> CheckResult:
    """Return an inapplicable check without creating a finding."""
    return CheckResult("not_applicable", reason=reason)


@dataclass
class Context:
    """Share crawl evidence with checks without performing additional crawling."""

    cfg: object
    site: SiteData
    fetcher: object

    @property
    def pages(self) -> list[Page]:
        """Only successful HTML responses participate in content checks."""
        return self.site.html_pages


def schema_types(node, out: set[str]) -> None:
    """Collect types recursively, including graphs and nested objects."""
    if isinstance(node, dict):
        value = node.get("@type")
        if isinstance(value, str):
            out.add(value)
        elif isinstance(value, list):
            out.update(str(v) for v in value)
        for child in node.values():
            schema_types(child, out)
    elif isinstance(node, list):
        for child in node:
            schema_types(child, out)


def schema_objects(node, out: list[dict]) -> None:
    """Collect all typed JSON-LD objects recursively, including nested values."""
    if isinstance(node, dict):
        if "@type" in node:
            out.append(node)
        for child in node.values():
            schema_objects(child, out)
    elif isinstance(node, list):
        for child in node:
            schema_objects(child, out)


# A. Indexing and availability


def a1_robots(ctx: Context, params: dict) -> CheckResult:
    """Report unreadable robots and missing sitemap directives or blocked discoveries."""
    site = ctx.site
    found = []
    if site.robots_error:
        found.append(
            {
                "url": site.site + "/robots.txt",
                "actual": f"not read: {site.robots_error}",
            }
        )
    elif site.robots_status != 200:
        found.append(
            {
                "url": site.site + "/robots.txt",
                "actual": f"response status {site.robots_status}",
            }
        )
    else:
        if not site.robots_sitemaps:
            found.append(
                {
                    "url": site.site + "/robots.txt",
                    "actual": "Sitemap directive missing",
                }
            )
        if site.robots_blocked:
            found.append(
                {
                    "url": site.site + "/robots.txt",
                    "actual": f"discovered URLs blocked from crawling: {len(site.robots_blocked)}, "
                    f"first {site.robots_blocked[0]}",
                }
            )
    return violation(found)


def _http_observation(ctx: Context, url: str) -> dict:
    """Повторно использует HTTP-наблюдение только для совпавшего адреса."""
    page = ctx.site.pages.get(normalize(url))
    if page and page.status is not None:
        key = http_url_key(url)
        if key == http_url_key(page.url):
            return {"status": page.status, "redirects": len(page.redirect_chain)}
        if page.final_url and key == http_url_key(page.final_url):
            return {"status": page.status, "redirects": 0}
    return ctx.fetcher.probe(url)


def a2_sitemap(ctx: Context, params: dict) -> CheckResult:
    """Проверяет до 100 адресов sitemap по их собственным HTTP-наблюдениям."""
    site = ctx.site
    if site.sitemap_error or site.sitemap_status != 200:
        reason = site.sitemap_error or f"response status {site.sitemap_status}"
        return violation([{"url": site.sitemap_url, "actual": reason}])
    if not site.sitemap_urls:
        return violation(
            [{"url": site.sitemap_url, "actual": "sitemap contains no URLs"}]
        )
    found = []
    planned = site.sitemap_urls[:100]
    checked, partial = 0, None
    for url in planned:
        observation = _http_observation(ctx, url)
        if observation.get("error") == "probe_limit":
            partial = (
                f"auxiliary request limit reached: "
                f"checked {checked} sitemap URLs out of {len(planned)}"
            )
            break
        status, redirects = observation["status"], observation["redirects"]
        checked += 1
        if status != 200:
            found.append({"url": url, "actual": f"response status {status}"})
        elif redirects:
            found.append(
                {"url": url, "actual": f"redirect in sitemap, hops {redirects}"}
            )
    return violation(found, partial)


def a3_sitemap_vs_crawl(ctx: Context, params: dict) -> CheckResult:
    """Compare normalized sitemap URLs with successful crawled HTML pages."""
    site = ctx.site
    if not site.sitemap_urls:
        return na("sitemap not read")
    in_sitemap = {normalize(u) for u in site.sitemap_urls}
    crawled = {p.url for p in site.pages.values() if p.ok_html}
    found = [
        {"url": url, "actual": "in sitemap, not discovered by crawling"}
        for url in sorted(in_sitemap - crawled)
    ]
    found += [
        {"url": url, "actual": "discovered by crawling, missing from sitemap"}
        for url in sorted(crawled - in_sitemap)
    ]
    return violation(found)


def a4_status(ctx: Context, params: dict) -> CheckResult:
    """Report crawl errors and responses with status 400 or greater."""
    found = []
    for page in ctx.site.pages.values():
        if page.error:
            found.append({"url": page.url, "actual": f"request failed: {page.error}"})
        elif page.status and page.status >= 400:
            found.append({"url": page.url, "actual": f"response status {page.status}"})
    return violation(found)


def a5_redirects(ctx: Context, params: dict) -> CheckResult:
    """Выявляет повторы HTTP-адресов и превышение допустимого числа переходов."""
    max_hops = params.get("max_hops", 1)
    found = []
    for page in ctx.site.pages.values():
        chain = page.redirect_chain
        if not chain:
            continue
        keys = [http_url_key(u) for u in chain] + [
            http_url_key(page.final_url or page.url)
        ]
        if len(set(keys)) < len(keys):
            found.append(
                {"url": page.url, "actual": f"redirect loop: {' → '.join(chain)}"}
            )
        elif len(chain) > max_hops:
            found.append(
                {"url": page.url, "actual": f"hops {len(chain)}: {' → '.join(chain)}"}
            )
    return violation(found)


def a6_canonical(ctx: Context, params: dict) -> CheckResult:
    """Проверяет исходные canonical и отмечает неполноту вспомогательных проверок."""
    found, unchecked = [], 0
    for page in ctx.pages:
        if not page.canonical:
            found.append({"url": page.url, "actual": "canonical missing"})
            continue
        if not urlsplit(page.canonical).scheme:
            found.append(
                {"url": page.url, "actual": f"relative canonical: {page.canonical}"}
            )
            continue
        observation = _http_observation(ctx, page.canonical)
        if observation.get("error") == "probe_limit":
            unchecked += 1
            continue
        status, redirects = observation["status"], observation["redirects"]
        if status != 200:
            found.append(
                {
                    "url": page.url,
                    "actual": f"canonical returns status {status}: {page.canonical}",
                }
            )
        elif redirects:
            found.append(
                {"url": page.url, "actual": f"canonical redirects: {page.canonical}"}
            )
    partial = (
        (f"auxiliary request limit reached: canonical not checked on {unchecked} pages")
        if unchecked
        else None
    )
    return violation(found, partial)


def a7_meta_robots(ctx: Context, params: dict) -> CheckResult:
    """Match indexing directives as substrings in both robots sources."""
    found = []
    for page in ctx.pages:
        for source, value in (
            ("meta robots", page.meta_robots),
            ("X-Robots-Tag", page.x_robots_tag),
        ):
            if not value:
                continue
            lowered = value.lower()
            hits = [d for d in ("noindex", "nofollow", "none") if d in lowered]
            if hits:
                found.append(
                    {"url": page.url, "actual": f"{source}: {', '.join(hits)}"}
                )
    return violation(found)


def a8_duplicate_urls(ctx: Context, params: dict) -> CheckResult:
    """Compare successful homepage targets; tied target counts retain set ordering."""
    variants = [
        v for v in ctx.site.home_variants if v["error"] is None and v["status"] == 200
    ]
    if not variants:
        return violation(
            [{"url": ctx.site.site, "actual": "no homepage variant returned 200"}]
        )
    targets = {v["final_key"] for v in variants}
    if len(targets) == 1:
        return CheckResult("ok")
    main = max(
        targets, key=lambda key: sum(1 for v in variants if v["final_key"] == key)
    )
    found = [
        {
            "url": v["url"],
            "actual": f"remains at {v['final_url']}, instead of redirecting to {main}",
        }
        for v in variants
        if v["final_key"] != main
    ]
    return violation(found)


def a9_broken_links(ctx: Context, params: dict) -> CheckResult:
    """Check each distinct link once and retain the first referring page."""
    site, found, partial = ctx.site, [], []
    internal_targets: dict[str, str] = {}
    external_targets: dict[str, str] = {}
    for page in ctx.pages:
        for link in page.links_internal:
            internal_targets.setdefault(link, page.url)
        for link in page.links_external:
            external_targets.setdefault(link, page.url)

    checked = 0
    for link, source in internal_targets.items():
        page = site.pages.get(link)
        if page and page.status is not None:
            status = page.status
        elif page and page.error:
            status = None
        else:
            probe = ctx.fetcher.probe(link)
            if probe.get("error") == "probe_limit":
                partial.append(
                    f"internal links checked {checked} out of {len(internal_targets)}"
                )
                break
            status = probe["status"]
        checked += 1
        if status is None or status >= 400:
            found.append(
                {
                    "url": link,
                    "actual": f"internal link from page {source}, status {status}",
                }
            )

    if params.get("check_external"):
        checked = 0
        for link, source in external_targets.items():
            probe = ctx.fetcher.probe(link)
            if probe.get("error") == "probe_limit":
                partial.append(
                    f"external links checked {checked} out of {len(external_targets)}"
                )
                break
            status = probe["status"]
            checked += 1
            if status is None or status >= 400:
                found.append(
                    {
                        "url": link,
                        "actual": f"external link from page {source}, status {status}",
                    }
                )
    reason = (
        "auxiliary request limit reached: " + "; ".join(partial) if partial else None
    )
    return violation(found, reason)


def a10_depth(ctx: Context, params: dict) -> CheckResult:
    """Report successful HTML pages beyond the configured crawl depth."""
    max_depth = params.get("max_depth", 3)
    found = [
        {"url": p.url, "actual": f"depth {p.depth}"}
        for p in ctx.pages
        if p.depth > max_depth
    ]
    return violation(found)


def a11_orphans(ctx: Context, params: dict) -> CheckResult:
    """Find successful non-home pages without links from successful HTML pages."""
    linked: set[str] = set()
    for page in ctx.pages:
        linked.update(page.links_internal)
    home = normalize(ctx.site.site)
    found = [
        {"url": p.url, "actual": "no internal links to page found"}
        for p in ctx.pages
        if p.url != home and p.url not in linked
    ]
    return violation(found)


def a12_soft404(ctx: Context, params: dict) -> CheckResult:
    """Require the nonexistent-path probe to return exactly 404."""
    probe = ctx.site.soft404
    if probe.get("error"):
        return na(f"probe failed: {probe['error']}")
    if probe.get("status") == 404:
        return CheckResult("ok")
    return violation(
        [
            {
                "url": probe.get("url"),
                "actual": f"nonexistent URL returns {probe.get('status')}",
            }
        ]
    )


def a13_ttfb(ctx: Context, params: dict) -> CheckResult:
    """Compare stored full-response duration with the configured threshold."""
    limit = params.get("max_ttfb_ms", 600)
    found = [
        {"url": p.url, "actual": f"{p.ttfb_ms:.0f} ms"}
        for p in ctx.pages
        if p.ttfb_ms and p.ttfb_ms > limit
    ]
    return violation(found)


# B. Content and metadata


def _text_field(ctx: Context, params: dict, attr: str, label: str) -> CheckResult:
    min_len, max_len = params.get("min_len", 0), params.get("max_len", 10**6)
    found, seen = [], {}
    for page in ctx.pages:
        value = getattr(page, attr)
        if not value:
            found.append({"url": page.url, "actual": f"{label} missing"})
            continue
        length = len(value)
        if length < min_len or length > max_len:
            found.append({"url": page.url, "actual": f"length {length} characters"})
        seen.setdefault(value.strip().lower(), []).append(page.url)
    if params.get("unique"):
        for value, urls in seen.items():
            if len(urls) > 1:
                for url in urls:
                    found.append(
                        {
                            "url": url,
                            "actual": f"{label} duplicated on {len(urls)} pages",
                        }
                    )
    return violation(found)


def b1_title(ctx: Context, params: dict) -> CheckResult:
    """Check title presence, length and optional case-insensitive uniqueness."""
    return _text_field(ctx, params, "title", "title")


def b2_description(ctx: Context, params: dict) -> CheckResult:
    """Check description presence, length and optional uniqueness."""
    return _text_field(ctx, params, "description", "description")


def b3_h1(ctx: Context, params: dict) -> CheckResult:
    """Count nonempty H1 headings; require exactly one."""
    found = []
    for page in ctx.pages:
        h1 = [h for h in page.headings.get("h1", []) if h.strip()]
        if len(h1) != 1:
            found.append({"url": page.url, "actual": f"H1 count on page: {len(h1)}"})
    return violation(found)


def b4_heading_order(ctx: Context, params: dict) -> CheckResult:
    """Check the set of heading levels without inspecting document order."""
    found = []
    for page in ctx.pages:
        levels = sorted(
            (level for level in range(1, 7) if page.headings.get(f"h{level}")),
        )
        gaps = [level for prev, level in zip([0] + levels, levels) if level - prev > 1]
        if gaps:
            found.append(
                {
                    "url": page.url,
                    "actual": f"heading levels skipped before h{gaps[0]}, present {['h%d' % level for level in levels]}",
                }
            )
    return violation(found)


def b5_img_alt(ctx: Context, params: dict) -> CheckResult:
    """Ignore empty alt values and report absent attributes on sourced images."""
    found = []
    for page in ctx.pages:
        # An empty alt marks a decorative image; only an absent attribute
        # on an image with a nonempty source is reported.
        missing = [
            img["src"] for img in page.images if img["src"] and img["alt"] is None
        ]
        if missing:
            found.append(
                {
                    "url": page.url,
                    "actual": f"missing alt attribute: {len(missing)}, first {missing[0]}",
                }
            )
    return violation(found)


def b6_word_count(ctx: Context, params: dict) -> CheckResult:
    """Apply the word threshold to every successful HTML page."""
    min_words = params.get("min_words", 300)
    found = [
        {"url": p.url, "actual": f"{p.word_count} words"}
        for p in ctx.pages
        if p.word_count < min_words
    ]
    return violation(found)


def b7_duplicate_content(ctx: Context, params: dict) -> CheckResult:
    """Compare text prefixes on pages with at least 50 words; equality passes."""
    max_overlap = params.get("max_overlap", 0.7)
    pages = [p for p in ctx.pages if p.word_count >= 50]
    if len(pages) < 2:
        return na("comparison requires 2 pages with text")
    found = []
    for i, left in enumerate(pages):
        for right in pages[i + 1 :]:
            matcher = SequenceMatcher(
                None, left.text[:5000], right.text[:5000], autojunk=False
            )
            if matcher.quick_ratio() <= max_overlap:
                continue
            ratio = matcher.ratio()
            if ratio > max_overlap:
                found.append(
                    {
                        "url": left.url,
                        "actual": f"overlap {ratio:.0%} with page {right.url}",
                    }
                )
    return violation(found)


def b8_url_shape(ctx: Context, params: dict) -> CheckResult:
    """Inspect the encoded URL path and count raw nonempty query components."""
    max_params = params.get("max_query_params", 2)
    require_ascii = params.get("require_ascii", True)
    found = []
    for page in ctx.pages:
        parts = urlsplit(page.url)
        if require_ascii and not parts.path.isascii():
            found.append(
                {"url": page.url, "actual": "path contains non-ASCII characters"}
            )
        if parts.path.lower() != parts.path:
            found.append({"url": page.url, "actual": "path contains uppercase letters"})
        if "_" in parts.path:
            found.append(
                {"url": page.url, "actual": "underscore separator instead of hyphen"}
            )
        count = len([p for p in parts.query.split("&") if p])
        if count > max_params:
            found.append({"url": page.url, "actual": f"query parameters: {count}"})
    return violation(found)


# C. Markup, mobile compatibility and security


def c1_jsonld(ctx: Context, params: dict) -> CheckResult:
    """Require parseable markup with at least one recognized type."""
    found = []
    for page in ctx.pages:
        if not page.jsonld:
            found.append({"url": page.url, "actual": "JSON-LD missing"})
            continue
        invalid = [b for b in page.jsonld if isinstance(b, dict) and "__invalid__" in b]
        if invalid:
            found.append(
                {"url": page.url, "actual": "JSON-LD block cannot be parsed as JSON"}
            )
            continue
        types: set[str] = set()
        schema_types(page.jsonld, types)
        if not types:
            found.append({"url": page.url, "actual": "no @type in markup"})
        elif not types & KNOWN_SCHEMA_TYPES:
            found.append(
                {
                    "url": page.url,
                    "actual": f"unrecognized type: {', '.join(sorted(types))}",
                }
            )
    return violation(found)


def c2_schema_fields(ctx: Context, params: dict) -> CheckResult:
    """Check truthiness of required fields without validating field formats."""
    found = []
    checked = 0
    for page in ctx.pages:
        objects: list[dict] = []
        schema_objects(page.jsonld, objects)
        for obj in objects:
            value = obj.get("@type")
            names = [value] if isinstance(value, str) else list(value or [])
            for name in names:
                required = SCHEMA_REQUIRED.get(str(name))
                if not required:
                    continue
                checked += 1
                missing = [f for f in required if not obj.get(f)]
                if missing:
                    found.append(
                        {
                            "url": page.url,
                            "actual": f"{name}: missing fields {', '.join(missing)}",
                        }
                    )
    if not checked:
        return na("no schema.org types with required fields on pages")
    return violation(found)


def c3_breadcrumbs(ctx: Context, params: dict) -> CheckResult:
    """Require BreadcrumbList only on pages below crawl depth zero."""
    nested = [p for p in ctx.pages if p.depth > 0]
    if not nested:
        return na("no nested pages, flat structure")
    found = []
    for page in nested:
        types: set[str] = set()
        schema_types(page.jsonld, types)
        if "BreadcrumbList" not in types:
            found.append(
                {"url": page.url, "actual": "BreadcrumbList missing from markup"}
            )
    return violation(found)


def c4_open_graph(ctx: Context, params: dict) -> CheckResult:
    """Check required tags and image status, silently skipping exhausted probes."""
    found = []
    for page in ctx.pages:
        missing = [tag for tag in OG_REQUIRED if not page.og.get(tag)]
        if missing:
            found.append(
                {"url": page.url, "actual": f"missing tags: {', '.join(missing)}"}
            )
            continue
        probe = ctx.fetcher.probe(page.og["og:image"])
        if probe.get("error") == "probe_limit":
            continue
        if probe["status"] != 200:
            found.append(
                {
                    "url": page.url,
                    "actual": f"og:image returns {probe['status']}: {page.og['og:image']}",
                }
            )
    return violation(found)


def c5_twitter_card(ctx: Context, params: dict) -> CheckResult:
    """Require all four basic Twitter metadata values."""
    found = []
    for page in ctx.pages:
        missing = [tag for tag in TWITTER_REQUIRED if not page.twitter.get(tag)]
        if missing:
            found.append(
                {"url": page.url, "actual": f"missing tags: {', '.join(missing)}"}
            )
    return violation(found)


def c6_viewport(ctx: Context, params: dict) -> CheckResult:
    """Match viewport patterns as searches, including the scale-prefix behavior."""
    found = []
    for page in ctx.pages:
        value = page.viewport or ""
        if not value:
            found.append({"url": page.url, "actual": "viewport meta tag missing"})
        elif not (VIEWPORT_RE.search(value) and SCALE_RE.search(value)):
            found.append({"url": page.url, "actual": f"viewport: {value}"})
    return violation(found)


def c7_lang(ctx: Context, params: dict) -> CheckResult:
    # This checks tag syntax only; matching the text language requires
    # language detection that these deterministic checks do not perform.
    """Validate language-tag syntax without checking whether a language exists."""
    found = []
    for page in ctx.pages:
        if not page.lang:
            found.append({"url": page.url, "actual": "html lang attribute missing"})
        elif not LANG_TAG_RE.fullmatch(page.lang.strip()):
            found.append(
                {
                    "url": page.url,
                    "actual": f"invalid language tag format: lang={page.lang}",
                }
            )
    return violation(found)


def c8_hreflang(ctx: Context, params: dict) -> CheckResult:
    """Check defaults and reciprocal links only for crawled successful targets."""
    pages = [p for p in ctx.pages if p.hreflang]
    if not pages:
        return na("hreflang not used on site")
    found = []
    for page in pages:
        langs = {h["lang"] for h in page.hreflang}
        if "x-default" not in langs:
            found.append({"url": page.url, "actual": "x-default missing"})
        for entry in page.hreflang:
            target = ctx.site.pages.get(normalize(entry["href"]))
            if target is None or not target.ok_html:
                continue
            back = {normalize(h["href"]) for h in target.hreflang}
            if page.url not in back:
                found.append(
                    {
                        "url": page.url,
                        "actual": f"variant {entry['href']} does not link back",
                    }
                )
    return violation(found)


def c9_https(ctx: Context, params: dict) -> CheckResult:
    """Check certificate evidence; exactly the configured days remaining passes."""
    cert = ctx.site.cert
    min_days = params.get("min_days_left", 30)
    if cert.get("error") == "not_https":
        return violation([{"url": ctx.site.site, "actual": "site uses http"}])
    if not cert.get("valid"):
        return violation(
            [
                {
                    "url": ctx.site.site,
                    "actual": f"certificate not verified: {cert.get('error')}",
                }
            ]
        )
    if cert["days_left"] < min_days:
        return violation(
            [{"url": ctx.site.site, "actual": f"expires in {cert['days_left']} days"}]
        )
    return CheckResult("ok")


def c10_mixed_content(ctx: Context, params: dict) -> CheckResult:
    """Report insecure resources collected on successful HTML pages."""
    found = []
    for page in ctx.pages:
        if page.insecure_resources:
            found.append(
                {
                    "url": page.url,
                    "actual": f"http resources: {len(page.insecure_resources)}, "
                    f"first {page.insecure_resources[0]}",
                }
            )
    return violation(found)


def c11_http_to_https(ctx: Context, params: dict) -> CheckResult:
    """Require first-hop 301 and a final HTTPS URL for answering HTTP variants."""
    http_variants = [
        v for v in ctx.site.home_variants if v["url"].startswith("http://")
    ]
    answered = [v for v in http_variants if v["error"] is None]
    if not answered:
        return na("site does not respond over http")
    found = []
    for variant in answered:
        if not variant["chain"]:
            found.append({"url": variant["url"], "actual": "no redirect to https"})
        elif variant["first_status"] != 301:
            found.append(
                {
                    "url": variant["url"],
                    "actual": f"redirect status {variant['first_status']}, instead of 301",
                }
            )
        elif urlsplit(variant["final_url"]).scheme != "https":
            found.append(
                {"url": variant["url"], "actual": f"points to {variant['final_url']}"}
            )
    return violation(found)


# Check registry

CHECKS = {
    "A1": a1_robots,
    "A2": a2_sitemap,
    "A3": a3_sitemap_vs_crawl,
    "A4": a4_status,
    "A5": a5_redirects,
    "A6": a6_canonical,
    "A7": a7_meta_robots,
    "A8": a8_duplicate_urls,
    "A9": a9_broken_links,
    "A10": a10_depth,
    "A11": a11_orphans,
    "A12": a12_soft404,
    "A13": a13_ttfb,
    "B1": b1_title,
    "B2": b2_description,
    "B3": b3_h1,
    "B4": b4_heading_order,
    "B5": b5_img_alt,
    "B6": b6_word_count,
    "B7": b7_duplicate_content,
    "B8": b8_url_shape,
    "C1": c1_jsonld,
    "C2": c2_schema_fields,
    "C3": c3_breadcrumbs,
    "C4": c4_open_graph,
    "C5": c5_twitter_card,
    "C6": c6_viewport,
    "C7": c7_lang,
    "C8": c8_hreflang,
    "C9": c9_https,
    "C10": c10_mixed_content,
    "C11": c11_http_to_https,
}

# Run checks depending on site-wide evidence after the other checks.
SITE_WIDE = ("A3", "A9", "A11", "B1", "B2", "B7")

# Allowed semantic-check identifiers for the analysis result.
LLM_CHECKS = ("B9", "B10", "B11", "B12", "B13", "C12", "C13")


def load_rules() -> dict[str, dict]:
    """Load the bundled registry independently of the working directory.

    Reject duplicate or misplaced identifiers before constructing the lookup.
    """
    from pathlib import Path

    import yaml

    path = Path(__file__).resolve().parents[1] / "criteria" / "rules.yaml"
    records = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("Rules must be a list")
    rules = {}
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            raise ValueError("Each rule must have a string id")
        check_id = record["id"]
        if check_id in rules:
            raise ValueError(f"Duplicate rule id: {check_id}")
        rules[check_id] = record
    code_ids = {key for key, rule in rules.items() if rule.get("who") == "code"}
    llm_ids = {key for key, rule in rules.items() if rule.get("who") == "llm"}
    if (
        set(rules) != set(CHECKS) | set(LLM_CHECKS)
        or code_ids != set(CHECKS)
        or llm_ids != set(LLM_CHECKS)
    ):
        raise ValueError("Rule registry does not match implemented checks")
    return rules
