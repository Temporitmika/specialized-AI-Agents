# Page comparison guide

Use observed URLs, rankings, query measurements and page features. Keep quoted titles, headings and other page text in the original language. Missing data limits the conclusions. Do not infer unseen page content or the cause of a change in rankings.

The program assigns finding types and severity from the rules. It establishes `absent` only when a complete measurement contains no result from the site. It establishes `behind` from two observed positions in the same measurement. Positions alone cannot justify changing or creating a page. The target page from the head query can be compared even when the site has no observed result.

## 1. Check page purpose

Compare the site's selected page and the rival for the same head query. Use JSON-LD types, titles, H1 and H2–H3, internal links, forms and tables. A catalogue with repeated headings and links to product pages, an article answering an informational question and a form for submitting a request serve different purposes. JSON-LD types such as `Article`, `Product`, `ItemList` and `LocalBusiness` can support the inference alongside the headings and structure. Use `mismatch` if a concrete observed difference in purpose calls for a change in page type or function. The program assigns `important`. Stop assessing this pair once its purpose mismatch is established.

## 2. Check coverage and presentation

For pages with the same purpose, compare the topics shown in H2–H3, visible word counts, tables, lists, forms, title and H1, and JSON-LD types. Name an observed subtopic missing from the site's page or a specific block needed to present material such as prices or comparisons. Tie an FAQ, review section or other named block to headings or structured data that support the claim. Differences in layout, number of illustrations or order of sections alone are insufficient.

When the lists of topics coincide, the length threshold is inclusive. The rival has at least 1.5 times the site's visible word count. At exactly 1.5 times, a `thin` finding still requires naming a specific missing block or subtopic grounded in the supplied features. Word count alone establishes a volume difference. Use `thin` for a substantiated gap. The program assigns `minor`.

## 3. Record the verdict and action

Return one verdict per available pair, including `no_material_difference` when the comparison finds no material difference. Cite features or quote short headings in the evidence. Where a change follows from `mismatch`, name the function or format the selected page should serve. For `thin`, state where to add the missing block and what it should cover. In both cases keep the action tied to the site's exact URL and the head query. Use the same wording when different pairs substantiate the same edit. Leave the action empty when the features supply no reason for a change.
