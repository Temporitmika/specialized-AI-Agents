# Report template

Use this structure for the complete audit report. Instructions, placeholders, and the label table are not report content. Resolve labels using the supplied `output_language`; write all other new prose in that language. Keep check IDs, source filenames, URLs, and quoted page text unchanged.

| Label | `en` | `ru` |
|---|---|---|
| Report title | SEO audit | SEO-аудит |
| Crawl count suffix | pages crawled | страниц обойдено |
| Summary | Summary | Сводка |
| `critical` | Critical | Критично |
| `important` | Important | Важно |
| `minor` | Minor | Желательно |
| No findings | No findings. | Находок нет. |
| Problem column | Problem | Проблема |
| Affected column | Pages affected | Затронуто страниц |
| Examples | Examples | Примеры |
| Remaining examples | and {remaining} more in {source_file} | и ещё {remaining} в {source_file} |
| Recommendation | What to do | Что сделать |
| Exceptions | Checked, not confirmed | Проверено, не подтвердилось |
| Address column | URL | Адрес |
| Exception reason column | Why the norm does not apply | Почему норма не применяется |
| Exception count explanation | These are supported exceptions allowed by the guide. They are not deducted from the original programmatic check counts. | Здесь перечислены подтверждённые исключения из методички. Они не вычитаются из исходных счётчиков программных проверок. |

## Header

Use one level-one heading: `{Report title} {domain}`.

Follow it with one italic line: `{domain} · {run date} · {pages_crawled} {Crawl count suffix}`.

Use the supplied site, run date, and crawl count. Do not infer a date or page count from the report text.

## Summary

Use the localized Summary label as a level-two heading. Write 3–5 sentences about the observed state of the checked pages, the most consequential supplied findings, and the number of findings at each severity from `report_totals`. Do not imply that the whole site was checked or that positions, traffic, or conversions were measured. Avoid a catalogue repeating every finding.

## Severity sections

Always include the three level-two severity headings in this order: `critical`, `important`, `minor`, using their localized labels.

Within each severity, order violation records by descending `affected_count`. At equal counts, put `scope: site` before `scope: page`. For remaining ties, preserve input order, taking `findings.json` records before `analysis.json` records. Preserve separate records even when IDs repeat.

If a level has no violation records, print only the localized No findings line below its heading. Otherwise, start with a table:

| id | {Problem column} | {Affected column} |
|---|---|---|
| {id} | {problem in 3–6 words} | {affected_count} |

Follow the table with one block per violation record in the same order:

### {id} — {problem}

Write 1–2 paragraphs describing the observed defect and its relevance under the guide. Preserve the supplied severity and count. Do not present a possible consequence as a measured event. Keep allowed page-purpose exceptions in the optional exception section below, without removing or reducing this block.

`{Examples}: {url}, {url}`

Use the record's prepared `presentation.checks` entry, identified by `source_file` and zero-based `record_index`. Print its `examples` in their given order, up to five URLs. If `remaining` is positive, append the localized Remaining examples phrase with that exact number and `source_file`. Programmatic records use `findings.json`; semantic records use `analysis.json`. Do not calculate the remainder from `affected_count`, remove repeated observations, or invent a URL when none is supplied. If the prepared list is empty, omit the examples line.

`**{Recommendation}:** {repair outcome and necessary actions, naming the place to change}`

Follow the guide's recommendation rules. State conditions when the correct repair method depends on unavailable facts. Do not add effort estimates or change the finding's priority.

## Optional exception section

After the three severity sections, include a level-two heading with the localized Exceptions label only when at least one exception is supported by supplied evidence and explicitly allowed by the guide.

Print the localized Exception count explanation, then this table:

| id | {Address column} | {Exception reason column} |
|---|---|---|
| {id} | {url} | {one sentence identifying the allowed exception and supporting evidence} |

Use one row per check and URL with a supported exception. A URL path alone does not establish the exception. Do not treat missing or truncated evidence as proof. Keep the underlying violation records, their severities, their `affected_count`, and `report_totals` unchanged.

If no exception is supported, omit this whole section. Do not add a conclusion after it or after the final severity section.
