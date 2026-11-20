# Report template

The program owns the report structure, labels, counts and tables. The author supplies only the prose under Run summary, in `language`. Preserve each quoted phrase, cluster ID, name, code and measurement in its original form.

| Label | `en` | `ru` |
|---|---|---|
| Title | Keyword core | Семантическое ядро |
| Summary | Run summary | Итог прогона |
| Seeds | Seed measurements | Замеры семян |
| Added phrases | Added phrases | Добавленные фразы |
| Status changes | Status changes | Смены статуса |
| Hypotheses | Coverage gaps and hypotheses | Пробелы и гипотезы |
| New clusters | New clusters | Новые кластеры |
| Rejections | Substantial rejections | Существенные отказы |
| Open findings | Outstanding review findings | Неснятые замечания критика |
| Clusters | Core clusters | Кластеры ядра |
| Empty section | None. | Нет. |
| Missing review | Review unavailable. | Рецензия недоступна. |
| Regions | Regions | Регионы |
| Phrase | Phrase | Фраза |
| Previous measurement | Previous measurement | Прежний замер |
| Current measurement | Current measurement | Текущий замер |
| Outcome | Outcome | Исход |
| Movement | Movement | Движение |
| Cluster ID | Cluster ID | Идентификатор кластера |
| Name | Name | Название |
| Measurement | Measurement | Замер |
| Reason | Reason | Основание |
| Status transition | Previous → new | Было → стало |
| Gap | Coverage gap | Пробел в охвате |
| Accepted membership | Accepted into the core | Принята в ядро |
| Member phrases | Phrases | Фразы |
| Review address | Record | Запись |
| Review note | Finding | Замечание |
| Head phrase | Head phrase | Головная фраза |
| Working phrase count | Working phrases | Рабочих фраз |

## Header

The program prints one level-one heading with the localized title and the site name. It supplies the run date, region codes, working phrase counts before and after calculation, counts of additions and exclusions, and measured and requested seed counts. It identifies the state described as the calculated result.

## Run summary

Write 1–3 sentences in `language` explaining the principal measured changes and decisions. Describe only evidence from the supplied run, such as a gap with confirmed demand, a significant change in a comparable pair of measurements or a reason for rejection. Mention a relevant limit on interpreting the results, such as missing measurements, when it affects the conclusion. When all candidates are rejected, explain the outcome using the supplied reasons. A run with no changes can be summarized in one sentence.

Return plain Markdown prose without headings, tables, code fences or front matter. Keep the phrasing concise and leave the listing of individual outcomes to the tables. When citing a phrase, name or measurement, copy its supplied value. Do not sum counts for a cluster, forecast traffic or attribute a cause to a measured change.

## Outcome sections

The program renders the localized level-two headings in the order below and prints the localized empty-section line where there are no records.

| Section | Included data |
|---|---|
| Seed measurements | Every seed request and its outcome. Show available previous and current measurements and significant comparable movement. Distinguish numeric zero, `null`, errors and quota skips. |
| Added phrases | Every accepted phrase with its assigned cluster, measured count and supplied reason. |
| Status changes | Every calculated transition and its basis. |
| Coverage gaps and hypotheses | Each hypothesis with its gap, measurement outcome and whether it was accepted into the calculated core. Insufficient demand can produce an excluded record. Distinguish insufficient demand from a missing measurement. |
| New clusters | Each valid new cluster with its assigned ID, name, reason and accepted members. |
| Substantial rejections | Each rejected candidate from `min_count` with its measured count and rejection reason. |
| Outstanding review findings | Findings that remain against the last reviewed version, with their exact decision addresses. Use the missing-review line if review was unavailable. |
| Core clusters | Every working cluster with its stable ID, name, head phrase, the head phrase's own latest measurement and the number of working phrases. Show missing head data for clusters without a measured active head phrase. |
