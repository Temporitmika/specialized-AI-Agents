# Report template

Use the following structure in the stated order. In each bracketed pair, use the left label for `en` or the right label for `ru`. Print one label in the report. Replace braces with run data. Italic parenthetical notes are instructions to omit from the report.

---

# [SEO report | SEO-отчёт] {site URL}

*{site URL} · {run date} · [Indexing | Индексирование] {from} — {to} ({N} [days | дней]) · [Queries | Запросы] {from} — {to} ({N} [days | дней]) · [SQI | ИКС] {value}*

*[Not collected | Не собрано]: {failed blocks and their reasons}.*

*(Omit the not-collected line when collection was complete.)*

## [Site condition | Состояние сайта]

*(3–5 sentences on the site as a whole. Lead with the fact with the greatest effect on pages in search and impressions. Give the finding count at each level. Leave individual analyses for their sections.)*

## [Indexing and traffic | Индексирование и трафик]

| [Metric / Метрика] | [Value / Значение] | [Change over window / За окно] |
|---|---|---|
| [Pages downloaded / Загружено страниц] | {value} | {change} |
| [Pages in search / В поиске] | {value} | {change} |
| [Impressions / Показы] | {value} | {change} |
| [Clicks / Клики] | {value} | {change} |
| CTR | {value}% | {change} [pp / п.п.] |
| [Average position / Средняя позиция] | {value} | {change} |

*(In table labels the language separator is a slash. Copy the supplied table values and changes. Use “no data” / «нет данных» for a missing cell, without a unit. Give the comparison dates for the window and the number of impressions represented by measured positions. Use the supplied coverage to identify which impressions contributed to the average.)*

*(After the table, give the beginning and end of the pages-in-search series. If the run contains removals in the window, give the leading reason, the number of distinct URLs, up to 5 examples and known crawl codes for those same URLs. State what remains in the search samples. Explain sustained movement in selected queries with the actual phrase, dates and values. Describe any unavailable block and the reason where it affects the analysis. Identify successfully read empty samples as such.)*

**[Action | Действие]:** {action from the removal reason entry}

*(Include this line when pages in search changed severalfold or only single digits remain in search despite double-digit crawl counts, and the run supplies the removal reason.)*

## [Findings | Находки]

### [Fatal | Критично] (FATAL)

*(At each level, give a summary table followed by one block per finding in the same order. For an empty level use just “No findings.” / «Находок нет.» in place of the table and blocks.)*

| [Type / Тип] | [Problem / Проблема] | [Affected / Затронуто] |
|---|---|---|
| {API type} | {issue in 3–6 words} | {scope} |

#### {API type} — {issue}

*(1–2 paragraphs on the issue and its effect, grounded in the run and the guide. Use “entire site” / «сайт целиком» for a site-wide issue.)*

[Examples | Примеры]: {URL}, {URL}

*(Give up to 5 URLs. If more are documented, end with “and {N} more in data.json” / «и ещё {N} в data.json». If the issue has no URL examples, omit the line.)*

**[Action | Действие]:** {one concrete action naming where to edit}

### [Critical | Серьёзно] (CRITICAL)

*(Use the same layout as for FATAL.)*

### [Possible issues | Возможные проблемы] (POSSIBLE_PROBLEM)

*(Use the same layout as for FATAL.)*

### [Recommendations | Рекомендации] (RECOMMENDATION)

*(Use the same layout as for FATAL.)*

## [What to do | Что сделать]

*(Start with applicable actions from the search analysis. Then list the diagnostic actions in API severity order, largest scope first within each level. Repeat the wording of each action verbatim.)*

1. {action} — {reason}
2. {action} — {API diagnostic type}
