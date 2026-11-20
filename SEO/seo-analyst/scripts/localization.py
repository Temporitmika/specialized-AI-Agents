"""Localize application-owned check prose without changing observations."""

from __future__ import annotations

import re
from copy import deepcopy

METADATA_RU = {
    "A1": (
        "robots.txt",
        "200, парсится, есть директива Sitemap, не закрывает продвигаемые разделы",
    ),
    "A2": (
        "sitemap.xml",
        "200, валидный XML, все URL отдают 200, нет редиректов внутри",
    ),
    "A3": (
        "Расхождение sitemap и краулинга",
        "нет страниц, присутствующих только в одном из 2 списков",
    ),
    "A4": ("HTTP-статусы страниц", "нет 4xx и 5xx"),
    "A5": ("Цепочки редиректов", "не более 1 хопа, нет циклов"),
    "A6": ("rel=canonical", "есть, абсолютный, ведёт на 200, не на редирект"),
    "A7": (
        "meta robots и X-Robots-Tag",
        "нет noindex и nofollow на продвигаемых страницах",
    ),
    "A8": (
        "Дубли адресов",
        "варианты главной — http и https, с www и без, со слэшем в конце и без — сведены "
        "редиректом к одному виду",
    ),
    "A9": ("Битые ссылки", "нет внутренних 404, внешние 404 перечислены"),
    "A10": ("Глубина клика от главной", "не глубже 3"),
    "A11": ("Страницы-сироты", "на каждую страницу есть внутренняя ссылка"),
    "A12": ("Soft 404", "несуществующий URL отдаёт 404, а не 200"),
    "A13": ("TTFB", "до 600 мс"),
    "B1": ("title", "есть, уникален по сайту, 30-60 символов"),
    "B2": ("description", "есть, уникален, 70-160 символов"),
    "B3": ("H1", "ровно один, непустой"),
    "B4": ("Иерархия заголовков", "без пропуска уровней"),
    "B5": ("alt у изображений", "заполнен у всех значимых img"),
    "B6": ("Объём текста", "не менее 300 слов на контентной странице"),
    "B7": ("Дубли контента между страницами", "пересечение текста ниже 70%"),
    "B8": ("Вид URL", "ЧПУ, латиница, без длинных параметров"),
    "B9": ("title отражает содержание", "заголовок соответствует содержимому страницы"),
    "B10": ("Согласованность title и H1", "об одном предмете, не механический дубль"),
    "B11": ("Качество description", "читается как сниппет, а не как обрывок текста"),
    "B12": ("Каннибализация тем", "2 страницы не борются за один запрос"),
    "B13": ("Осмысленность alt", "описывает изображение, а не имя файла"),
    "C1": ("JSON-LD", "есть, валидный JSON, распознанный тип schema.org"),
    "C2": ("Обязательные поля схемы", "заполнены для заявленного типа"),
    "C3": ("Хлебные крошки в разметке", "BreadcrumbList на вложенных страницах"),
    "C4": (
        "Open Graph",
        "og:title, og:description, og:image, og:url заполнены, картинка отдаёт 200",
    ),
    "C5": ("Twitter Card", "есть базовый набор"),
    "C6": ("viewport", "width=device-width, initial-scale=1"),
    "C7": ("lang в html", "задан, код языка по стандарту"),
    "C8": ("hreflang", "при мультиязычности взаимные ссылки, есть x-default"),
    "C9": ("HTTPS", "сертификат валиден, до истечения больше 30 дней"),
    "C10": ("Mixed content", "нет http-ресурсов на https-странице"),
    "C11": ("Редирект http на https", "301"),
    "C12": ("Уместность типа schema", "Article на статье, Product на товаре"),
    "C13": ("og-тексты отражают страницу", "не шаблон, одинаковый для всего сайта"),
}

TEMPLATES_RU = {
    "A1": [
        ("not read: {0}", "не прочитан: {0}"),
        ("response status {0}", "код ответа {0}"),
        ("Sitemap directive missing", "нет директивы Sitemap"),
        (
            "discovered URLs blocked from crawling: {0}, first {1}",
            "закрыты обходом найденные адреса: {0}, первый {1}",
        ),
    ],
    "A2": [
        ("sitemap contains no URLs", "карта не содержит ни одного URL"),
        ("response status {0}", "код ответа {0}"),
        ("redirect in sitemap, hops {0}", "редирект внутри карты, хопов {0}"),
    ],
    "A3": [
        ("sitemap not read", "карта сайта не прочитана"),
        (
            "in sitemap, not discovered by crawling",
            "есть в sitemap, обходом не найдена",
        ),
        (
            "discovered by crawling, missing from sitemap",
            "найдена обходом, в sitemap отсутствует",
        ),
    ],
    "A4": [
        ("request failed: {0}", "запрос не выполнен: {0}"),
        ("response status {0}", "код ответа {0}"),
    ],
    "A5": [
        ("redirect loop: {0}", "цикл редиректов: {0}"),
        ("hops {0}: {1}", "хопов {0}: {1}"),
    ],
    "A6": [
        ("canonical missing", "canonical отсутствует"),
        ("relative canonical: {0}", "canonical относительный: {0}"),
        ("canonical returns status {0}: {1}", "canonical ведёт на код {0}: {1}"),
        ("canonical redirects: {0}", "canonical ведёт на редирект: {0}"),
    ],
    "A8": [
        ("no homepage variant returned 200", "ни один вариант главной не ответил 200"),
        (
            "remains at {0}, instead of redirecting to {1}",
            "остаётся на {0}, а не сведён к {1}",
        ),
    ],
    "A9": [
        (
            "internal link from page {0}, status {1}",
            "внутренняя ссылка со страницы {0}, код {1}",
        ),
        (
            "external link from page {0}, status {1}",
            "внешняя ссылка со страницы {0}, код {1}",
        ),
    ],
    "A10": [("depth {0}", "глубина {0}")],
    "A11": [
        ("no internal links to page found", "внутренних ссылок на страницу не найдено")
    ],
    "A12": [
        ("probe failed: {0}", "зонд не выполнен: {0}"),
        ("nonexistent URL returns {0}", "несуществующий адрес отдаёт {0}"),
    ],
    "A13": [("{0} ms", "{0} мс")],
    "": [
        ("{0} missing", "{0} отсутствует"),
        ("length {0} characters", "длина {0} символов"),
        ("{0} duplicated on {1} pages", "{0} повторяется на {1} страницах"),
    ],
    "B3": [("H1 count on page: {0}", "H1 на странице: {0}")],
    "B4": [
        (
            "heading levels skipped before h{0}, present {1}",
            "пропущены уровни перед h{0}, есть {1}",
        )
    ],
    "B5": [
        ("missing alt attribute: {0}, first {1}", "без атрибута alt: {0}, первый {1}")
    ],
    "B6": [("{0} words", "{0} слов")],
    "B7": [
        (
            "comparison requires 2 pages with text",
            "для сравнения нужно 2 страницы с текстом",
        ),
        ("overlap {0} with page {1}", "пересечение {0} со страницей {1}"),
    ],
    "B8": [
        ("path contains non-ASCII characters", "путь содержит не-ASCII символы"),
        ("path contains uppercase letters", "путь содержит заглавные буквы"),
        (
            "underscore separator instead of hyphen",
            "разделитель подчёркиванием вместо дефиса",
        ),
        ("query parameters: {0}", "параметров запроса: {0}"),
    ],
    "C1": [
        ("JSON-LD missing", "JSON-LD отсутствует"),
        (
            "JSON-LD block cannot be parsed as JSON",
            "блок JSON-LD не разбирается как JSON",
        ),
        ("no @type in markup", "в разметке нет @type"),
        ("unrecognized type: {0}", "тип не распознан: {0}"),
    ],
    "C2": [
        ("{0}: missing fields {1}", "{0}: не заполнены {1}"),
        (
            "no schema.org types with required fields on pages",
            "на страницах нет типов schema.org с обязательными полями",
        ),
    ],
    "C3": [
        ("no nested pages, flat structure", "вложенных страниц нет, структура плоская"),
        ("BreadcrumbList missing from markup", "BreadcrumbList в разметке нет"),
    ],
    "C4": [
        ("missing tags: {0}", "нет тегов: {0}"),
        ("og:image returns {0}: {1}", "og:image отдаёт {0}: {1}"),
    ],
    "C5": [("missing tags: {0}", "нет тегов: {0}")],
    "C6": [("viewport meta tag missing", "мета-тег viewport отсутствует")],
    "C7": [
        ("html lang attribute missing", "атрибут lang у html не задан"),
        (
            "invalid language tag format: lang={0}",
            "код языка не по стандарту: lang={0}",
        ),
    ],
    "C8": [
        ("hreflang not used on site", "hreflang на сайте не используется"),
        ("x-default missing", "нет x-default"),
        ("variant {0} does not link back", "версия {0} не ссылается обратно"),
    ],
    "C9": [
        ("site uses http", "сайт открывается по http"),
        ("certificate not verified: {0}", "сертификат не проверен: {0}"),
        ("expires in {0} days", "до истечения {0} дней"),
    ],
    "C10": [("http resources: {0}, first {1}", "http-ресурсов: {0}, первый {1}")],
    "C11": [
        ("site does not respond over http", "по http сайт не отвечает"),
        ("no redirect to https", "редиректа на https нет"),
        ("redirect status {0}, instead of 301", "редирект кодом {0}, а не 301"),
        ("points to {0}", "ведёт на {0}"),
    ],
}

TEMPLATES_RU["B1"] = TEMPLATES_RU.pop("")
TEMPLATES_RU["B2"] = TEMPLATES_RU["B1"]
TEMPLATES_RU["A2"].append(
    (
        "auxiliary request limit reached: checked {0} sitemap URLs out of {1}",
        "исчерпан предел вспомогательных запросов: проверено {0} URL карты из {1}",
    )
)
METADATA_RU["JS"] = ("Сайт рендерится на клиенте", "разметка отдаётся сервером")
TEMPLATES_RU["JS"] = [
    (
        "title and H1 are missing on more than a third of pages",
        "title и H1 отсутствуют более чем на трети страниц",
    )
]


def _translate(text: str, templates: list[tuple[str, str]]) -> str:
    for source, target in templates:
        parts = re.split(r"\{\d+\}", source)
        pattern = "(.*?)".join(re.escape(part) for part in parts)
        match = re.fullmatch(pattern, text, flags=re.DOTALL)
        if match:
            return target.format(*match.groups())
    return text


def localize_records(records: list[dict], language: str) -> list[dict]:
    """Translate owned prose for Russian output, preserving data and model notes.

    English results are returned unchanged. Russian results are copied so that
    localization never changes the underlying check output.
    """
    if language != "ru":
        return records
    localized = deepcopy(records)
    for record in localized:
        check_id = record["id"]
        if check_id in METADATA_RU:
            record["name"], record["norm"] = METADATA_RU[check_id]
        if record.get("who") != "code":
            continue
        templates = TEMPLATES_RU.get(check_id, [])
        for finding in record.get("findings", []):
            if isinstance(finding.get("actual"), str):
                finding["actual"] = _translate(finding["actual"], templates)
            if check_id == "JS" and finding.get("url") == "entire site":
                finding["url"] = "весь сайт"
        if isinstance(record.get("reason"), str):
            reason = record["reason"]
            if check_id == "A9" and reason.startswith(
                "auxiliary request limit reached: "
            ):
                details = reason.removeprefix("auxiliary request limit reached: ")
                parts = [
                    _translate(
                        part,
                        [
                            (
                                "internal links checked {0} out of {1}",
                                "внутренних ссылок проверено {0} из {1}",
                            ),
                            (
                                "external links checked {0} out of {1}",
                                "внешних ссылок проверено {0} из {1}",
                            ),
                        ],
                    )
                    for part in details.split("; ")
                ]
                record["reason"] = (
                    "исчерпан предел вспомогательных запросов: " + "; ".join(parts)
                )
            else:
                record["reason"] = _translate(reason, templates)
        if record.get("error") == "check_failed":
            record["error"] = "Проверка завершилась ошибкой"
    return localized
