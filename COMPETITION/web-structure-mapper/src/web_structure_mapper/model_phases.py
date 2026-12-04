"""Builds maps from observations and stores comparisons and reviews as they arrive."""

from collections import Counter, defaultdict
from collections.abc import Sequence

import httpx2

from .empty_review import review_empty_result
from .model_schemas import (
    Advice,
    AnalysisData,
    AuthorDecision,
    AuthorResponse,
    Cell,
    CompareAnswer,
    ComparisonPart,
    ComparisonRow,
    Limitation,
    Observation,
    Recommendation,
    RejectedRecommendation,
    ReviewAnswer,
    ReviewRound,
    ReviseAnswer,
    Section,
    SiteCrawl,
    build_site_map,
    compact_observations,
    compact_section,
)
from .openrouter import ModelError, call_model
from .report import missing_pair_sections
from .run_files import RunFiles


def _extend(target: list, values) -> None:
    for value in values:
        if value not in target:
            target.append(value)


def _parts(values: Sequence):
    middle = len(values) // 2
    return values[:middle], values[middle:]


def _ids(section: Section):
    return dict.fromkeys([
        section.id, *section.entry_ids, *section.evidence_ids,
        *(key for path in section.paths for key in path.observation_ids),
    ])


def _wire_section(section: Section, aliases: dict[str, str]) -> dict:
    wire = section.model_dump(mode="json")
    wire["id"] = aliases[section.id]
    for field in ("entry_ids", "evidence_ids"):
        wire[field] = [aliases[key] for key in wire[field]]
    for path in wire["paths"]:
        path["observation_ids"] = [aliases[key] for key in path["observation_ids"]]
    return wire


def _section_context(section: Section, sources, *, structure_only: bool) -> Section:
    # Each path retains its own evidence even when text examples are omitted.
    paths = [path.model_copy(update={"observation_ids": path.observation_ids[:1]}) for path in section.paths]
    entries = list(dict.fromkeys([section.id, *(key for path in paths for key in path.observation_ids)]))
    if not structure_only and len(section.evidence_ids) <= 8:
        return section
    evidence = list(entries)
    if not structure_only:
        # One example of each type, then the closest remaining evidence.
        materials = [key for key in section.evidence_ids if key not in section.entry_ids]
        examples = {}
        for key in materials:
            examples.setdefault(sources[key].location, key)
        evidence.extend(list(dict.fromkeys([*examples.values(), *materials]))[:4])
    return section.model_copy(update={"paths": paths, "entry_ids": entries, "evidence_ids": evidence})


def _wire_observations(subset, visible, aliases, structure_only):
    sections_by_url = {s.url: aliases[s.id] for group in subset.values() for s in group if s.url}
    descriptors = {s.id: s for group in subset.values() for s in group}
    observations = {}
    for key, obs in visible.items():
        material = obs.model_dump(mode="json", exclude_defaults=True, exclude={"path"}) | {"id": aliases[key]}
        if structure_only:
            material.pop("excerpt", None)
        if len(visible) > 50:
            # Section URLs and their original labels are already present in the map.
            material.pop("title", None)
            if section := descriptors.get(key):
                if material.get("label") == section.label:
                    material.pop("label", None)
                if material.get("target_url") == section.url:
                    material.pop("target_url", None)
            for field in ("source_url", "target_url"):
                if ref := sections_by_url.get(material.get(field)):
                    material[field.removesuffix("_url") + "_section_id"] = ref
                    del material[field]
            if obs.location in {"menu", "submenu", "breadcrumbs", "footer", "html_map", "sitemap"}:
                material.pop("excerpt", None)
            elif material.get("excerpt"):
                material["excerpt"] = material["excerpt"][:240]
        observations[aliases[key]] = material
    return compact_observations(observations)


def _coverage(data: AnalysisData, sites, visible):
    result = {}
    for crawl in data.crawls:
        if crawl.site not in sites:
            continue
        limits = Counter(
            (limit.phase, limit.reason) for limit in data.limitations
            if crawl.site in limit.sites and all(site in sites for site in limit.sites)
        )
        result[crawl.site] = {
            "stop_reason": crawl.stop_reason,
            "pages_read": crawl.pages_read,
            "skips": dict(Counter(skip.reason for skip in crawl.skips)),
            "unchecked_branches": dict(Counter(skip.reason for skip in crawl.unchecked_branches)),
            "related_skips": [
                {"url": skip.url, "reason": skip.reason} for skip in crawl.unchecked_branches
                if any(key in visible for key in skip.observation_ids)
            ],
            "limitations": [
                {"phase": phase, "reason": reason, "parts": count} for (phase, reason), count in limits.items()
            ],
        }
    return result


def _material(obs: Observation):
    return obs.model_dump(mode="json", exclude_defaults=True)


def _row_sites(row: ComparisonRow):
    return {site for site, cell in row.cells.items() if cell.status == "сопоставлено"}


def _union_row(target: ComparisonRow, source: ComparisonRow):
    for site, candidate in source.cells.items():
        cell = target.cells[site]
        if candidate.status == "сопоставлено":
            cell.status = candidate.status
            _extend(cell.section_ids, candidate.section_ids)
            _extend(cell.evidence_ids, candidate.evidence_ids)
        elif cell.status == "не сопоставлено":
            cell.status = candidate.status
    _extend(target.author_call_ids, source.author_call_ids)


class ModelPhases:
    """Runs phases within the shared run budget, allowing the transport to be replaced."""

    def __init__(self, run: RunFiles, api_key: str, *, transport: httpx2.AsyncBaseTransport | None = None):
        self.run = run
        self.api_key = api_key
        self.transport = transport
        self.own = run.config.site
        self.sites = [self.own, *run.config.competitors]
        self.instructions = {
            role: (run.config.resources / "prompts" / f"{role}.md").read_text(encoding="utf-8")
            for role in ("author", "critic")
        }

    def _save(self, data):
        self.run.save_data(data.model_dump(mode="json"))

    def _limit(self, data, phase, sites, reason, items):
        data.limitations.append(Limitation(phase=phase, sites=list(sites), reason=reason, items=list(items)))
        self._save(data)

    async def _call(
        self, phase, payload, output, *, pair=None, recommendations=(), reason="initial",
        round_number=None, competitors=None,
    ):
        role = "critic" if phase == "review" else "author"
        return await call_model(
            run=self.run, role=role, phase=phase, api_key=self.api_key,
            instructions=self.instructions[role], data={"phase": phase, **payload}, output_type=output,
            reason=reason, site=self.own if not recommendations else None, recommendations=recommendations,
            retries=0 if phase == "revise" else 1, transport=self.transport,
            competitors=(pair,) if pair else competitors, pair=pair, round_number=round_number,
        )

    async def analyze(self, crawls: list[SiteCrawl]) -> AnalysisData:
        """Builds maps locally and saves each pair’s result before moving to the next."""
        data = AnalysisData(crawls=crawls, maps={site: [] for site in self.sites})
        for crawl in crawls:
            if crawl.site in data.maps:
                data.maps[crawl.site] = build_site_map(crawl)
        self._save(data)
        sources = {obs.id: obs for crawl in crawls for obs in crawl.observations}
        compact = {site: [compact_section(section, sources) for section in sections]
                   for site, sections in data.maps.items()}
        for rival in self.sites[1:]:
            pair = (self.own, rival)
            if not all(compact[site] for site in pair):
                self._limit(data, "compare", pair, "нет карты для сравнения", [])
                continue
            maps = {site: compact[site] for site in pair}
            await self._compare_pair(data, rival, maps, sources)
        return data

    async def _compare_pair(self, data, rival, maps, sources):
        # Numbering is stable for the initial submission and this pair’s follow-up.
        aliases = {key: str(n) for n, key in enumerate(dict.fromkeys(
            key for sections in maps.values() for section in sections for key in _ids(section)
        ), 1)}
        focus = None
        saved_rows = {}
        reason = "initial"
        for turn in range(2):
            try:
                result = await self._compare_once(data, rival, maps, sources, aliases, focus,
                                                  saved_rows, reason)
            except ModelError as error:
                if error.code == "length" and turn == 0:
                    reason = "retry:length"
                    continue
                self._limit(data, "compare", maps, error.code, sorted(focus or ()))
                return

            missing = missing_pair_sections(data, self.own, rival)
            focus = {section.id for sections in missing.values() for section in sections}
            if not focus and not result.truncated:
                return
            if turn == 1:
                self._limit(data, "compare", maps,
                            "length" if result.truncated else "не все разделы получили исход", sorted(focus))
                return
            # If truncated after the row array, the response may not yet contain all recommendations.
            if result.truncated:
                saved_rows = {-row.number: row for row in data.rows if result.call_id in row.author_call_ids}
            reason = "coverage_followup"

    async def _compare_once(self, data, rival, maps, sources, aliases, focus, saved_rows, reason, *, structure_only=False):
        subset = dict(maps)
        if focus == set():
            subset = {site: [] for site in maps}
        elif focus:
            for site, opposite in ((self.own, rival), (rival, self.own)):
                if not any(s.id in focus for s in maps[opposite]):
                    subset[site] = [s for s in maps[site] if s.id in focus]
        original = subset
        subset = {site: [_section_context(s, sources, structure_only=structure_only) for s in group]
                  for site, group in original.items()}
        # Recommendations for already received rows need evidence even outside the set of omissions.
        carried = {key for row in saved_rows.values() for site in maps for key in row.cells[site].evidence_ids}
        if saved_rows:
            # A recommendation also needs evidence within the pages of the saved row.
            row_sections = {key for row in saved_rows.values() for site in maps for key in row.cells[site].section_ids}
            for group in maps.values():
                for section in group:
                    if section.id in row_sections:
                        carried.update(_section_context(section, sources, structure_only=structure_only).evidence_ids)
        keys = dict.fromkeys(key for sections in subset.values() for section in sections for key in _ids(section))
        keys.update(dict.fromkeys(sorted(carried.intersection(aliases))))
        visible = {key: sources[key] for key in keys}
        decode = {aliases[key]: key for key in keys}
        coverage = _coverage(data, subset, visible)
        wire_maps = {}
        for site, sections in subset.items():
            coverage[site].update(sections_in_part=len(sections), total_sections=len(maps[site]),
                                  partial=(len(sections) < len(maps[site]) or any(
                                      len(a.evidence_ids) < len(b.evidence_ids)
                                      for a, b in zip(sections, original[site], strict=True))))
            wire_maps[site] = [_wire_section(s, aliases) for s in sections]
        payload = {
            "maps": wire_maps,
            **_wire_observations(subset, visible, aliases, structure_only),
            "coverage": coverage,
        }
        if reason == "retry:length":
            payload["previous_response"] = "length"
        if focus is not None:
            payload["focus_section_ids"] = [aliases[key] for key in sorted(focus)]
        if saved_rows:
            payload["previous_rows"] = [
                {"number": number, "purpose": row.purpose,
                 "accepted_changes": [a.change for a in data.recommendations
                                      if a.row_number == row.number and a.competitor == rival],
                 "evidence_ids": [aliases[key] for site in maps for key in row.cells[site].evidence_ids
                                  if key in visible]}
                for number, row in saved_rows.items()
            ]
        try:
            result = await self._call("compare", payload, CompareAnswer, pair=rival, reason=reason)
        except ModelError as error:
            # This rejection occurs before an attempt is charged. Preserve all sections and paths.
            if error.code == "context_length" and error.call_id is None and not structure_only:
                return await self._compare_once(data, rival, maps, sources, aliases, focus, saved_rows,
                                                reason, structure_only=True)
            raise
        for draft in result.output.rows:
            draft.section_ids = [decode[key] for key in draft.section_ids if key in decode]
            draft.evidence_ids = [decode[key] for key in draft.evidence_ids if key in decode]
        for advice in result.output.recommendations:
            advice.evidence_ids = [decode[key] for key in advice.evidence_ids if key in decode]
        self._record_comparison(data, subset, visible, coverage, result, focus, saved_rows)
        self._save(data)
        return result

    def _record_comparison(self, data, maps, visible, coverage, result, focus, saved_rows):
        owners = {obs.id: crawl.site for crawl in data.crawls for obs in crawl.observations}
        sections = {section.id: section for group in maps.values() for section in group}
        rows = dict(saved_rows)
        parts = {
            site: ComparisonPart(
                section_ids=[section.id for section in group], total_sections=len(data.maps[site]),
                observation_ids=list(dict.fromkeys(key for section in group for key in _ids(section))),
            ) for site, group in maps.items() if coverage[site]["partial"]
        }
        if parts:
            data.comparison_parts[result.call_id] = parts
        numbers = result.row_numbers or range(1, len(result.output.rows) + 1)
        for index, draft in zip(numbers, result.output.rows, strict=True):
            purpose = draft.purpose.strip()
            chosen = [sections[key] for key in dict.fromkeys(draft.section_ids) if key in sections]
            if not chosen or not purpose or (focus is not None and focus.isdisjoint(draft.section_ids)):
                continue
            cells = {site: Cell() for site in self.sites}
            for section in chosen:
                cell = cells[owners[section.id]]
                cell.section_ids.append(section.id)
                cell.evidence_ids.append(section.id)
            for key in draft.evidence_ids:
                if key in visible:
                    _extend(cells[owners[key]].evidence_ids, [key])
            for site, cell in cells.items():
                if cell.evidence_ids:
                    cell.status = "сопоставлено"
                elif site in maps and site in draft.checked_absent:
                    scope = coverage[site]
                    incomplete = scope["partial"] or scope["skips"] or scope["unchecked_branches"] or scope["limitations"]
                    cell.status = "недостаточно данных" if incomplete else "не найден в просмотренной части"
            row = ComparisonRow(number=len(data.rows) + 1, purpose=purpose, cells=cells, author_call_ids=[result.call_id])
            # Section identifiers are stable across pairwise responses; author row numbers are not.
            key_site = self.own if cells[self.own].section_ids else owners[chosen[0].id]
            existing = next((
                old for old in data.rows
                if old.purpose.casefold() == purpose.casefold()
                and set(old.cells[key_site].section_ids) == set(cells[key_site].section_ids)
                and (key_site == self.own or not old.cells[self.own].section_ids)
            ), None)
            if existing:
                _union_row(existing, row)
                row = existing
            else:
                data.rows.append(row)
            rows[index] = row
        for draft in result.output.recommendations:
            row = rows.get(draft.row_number)
            try:
                if row is None:
                    raise ValueError("Строка сравнения не подтверждена")
                advice = self._advice(draft, row, visible, owners)
            except ValueError as error:
                data.rejected_recommendations.append(RejectedRecommendation(
                    author_call_id=result.call_id, draft=draft, reason=str(error),
                ))
                continue
            if not any(Advice.model_validate(old.model_dump()) == advice for old in data.recommendations):
                data.recommendations.append(Recommendation(
                    **advice.model_dump(), number=len(data.recommendations) + 1,
                    links=self._links(advice, visible), author_call_ids=[result.call_id],
                ))

    def _advice(self, draft, row, visible, owners):
        if not all(text.strip() for text in (draft.change, draft.place, draft.benefit, draft.difference)):
            raise ValueError("Не заполнено изменение, место, польза или отличие")
        ids = [key for key in dict.fromkeys(draft.evidence_ids) if key in visible]
        competitor = draft.competitor
        if competitor not in self.run.config.competitors:
            candidates = {owners[key] for key in ids} - {self.own}
            if len(candidates) != 1 or competitor.strip().lower().startswith(("http://", "https://")):
                raise ValueError("Конкурент не определён однозначно по адресу и основаниям совета")
            competitor = candidates.pop()
        if competitor not in _row_sites(row):
            raise ValueError("Конкурент не подтверждён в строке сравнения")
        sides = {self.own, competitor}
        ids = [key for key in ids if owners[key] in sides]
        if {owners[key] for key in ids} != sides:
            raise ValueError("Нет подтверждённых оснований с обеих сторон")
        return draft.model_copy(update={"competitor": competitor, "evidence_ids": ids,
                                        "row_number": row.number})

    @staticmethod
    def _links(advice, observations):
        return {key: observations[key].target_url or observations[key].source_url for key in advice.evidence_ids}

    async def review(self, data: AnalysisData) -> AnalysisData:
        """Conducts up to 3 shared rounds and gives the author the final word."""
        sources = {obs.id: obs for crawl in data.crawls for obs in crawl.observations}
        owners = {obs.id: crawl.site for crawl in data.crawls for obs in crawl.observations}
        rows = {row.number: row for row in data.rows}
        completed = 0
        pending = [
            item for item in data.recommendations
            if not (item.is_final or item.skip_reason or item.review_history)
            and item.last_reviewed_version != item.version
        ]
        if not (data.recommendations or data.withdrawn_recommendations):
            pending, completed = await review_empty_result(self, data, rows, sources, owners)
        for round_number in range(completed + 1, 4):
            if not pending:
                break
            disputed = await self._review_part(data, pending, rows, sources, owners, round_number)
            if not disputed:
                break
            pending = await self._revise(data, disputed, rows, sources, owners, round_number)
        return data

    def _review_item(self, data, item, row, sources, owners):
        sites = (self.own, item.competitor)
        evidence_ids = dict.fromkeys(item.evidence_ids)
        previous_review = None
        if item.review_history:
            previous = item.review_history[-1]
            previous_review = previous.model_dump(mode="json")
            if previous.advice:
                evidence_ids.update(dict.fromkeys(previous.advice.evidence_ids))
            if previous.author_response:
                evidence_ids.update(dict.fromkeys(previous.author_response.evidence_ids))
            if previous.version == 0:
                for empty in data.empty_result_history:
                    if empty.review_call_id == previous.review_call_id:
                        previous_review["evidence_ids"] = empty.review.evidence_ids
                        evidence_ids.update(dict.fromkeys(empty.review.evidence_ids))
        observations = {
            key: sources[key].model_dump(mode="json", exclude_defaults=True, exclude={"id"})
            | {"site": owners[key]}
            for key in evidence_ids
        }
        coverage = _coverage(data, sites, observations)
        for call_id in item.author_call_ids:
            for site, part in data.comparison_parts.get(call_id, {}).items():
                if site in coverage:
                    coverage[site].setdefault("comparison_parts", []).append({
                        "sections_in_part": len(part.section_ids),
                        "total_sections": part.total_sections,
                    })
        record = {
            "number": item.number, "version": item.version,
            "advice": item.model_dump(include=set(Advice.model_fields)),
            "row": {"purpose": row.purpose,
                    "cells": {site: row.cells[site].status for site in sites}},
            **compact_observations(observations),
            "coverage": coverage,
        }
        if previous_review is not None:
            record["previous_review"] = previous_review
        if item.kind == "create":
            record["own_sections"] = [
                {"label": section.label, "url": section.url,
                 "paths": list(dict.fromkeys(tuple(part.label for part in path.items) for path in section.paths))}
                for section in data.maps[self.own]
            ]
        return record

    def _revision_item(self, data, item, row, sources):
        sites = [self.own, item.competitor]
        cells = {site: row.cells[site] for site in sites}
        sections = [
            compact_section(section, sources) for site in sites for section in data.maps[site]
            if section.id in cells[site].section_ids
        ]
        ids = dict.fromkeys([
            *item.evidence_ids, *(key for cell in cells.values() for key in cell.evidence_ids),
            *(key for section in sections for path in section.paths for key in path.observation_ids),
        ])
        coverage = _coverage(data, sites, ids)
        for call_id in item.author_call_ids:
            for site, part in data.comparison_parts.get(call_id, {}).items():
                if site in coverage:
                    coverage[site].setdefault("comparison_parts", []).append({
                        "call_id": call_id, "section_ids": part.section_ids, "total_sections": part.total_sections,
                        "observations_in_part": len(part.observation_ids),
                    })
        record = {
            "number": item.number, "version": item.version,
            "advice": item.model_dump(include=set(Advice.model_fields) | {"links"}),
            "row": {"number": row.number, "purpose": row.purpose,
                    "cells": {site: cell.model_dump() for site, cell in cells.items()},
                    "sections": [section.model_dump(include={"id", "label", "url", "paths"}) for section in sections]},
            "observations": {key: _material(sources[key]) for key in ids},
            "coverage": coverage,
        }
        if item.kind == "create":
            record["own_sections"] = [
                {"label": section.label, "url": section.url,
                 "paths": [[part.model_dump() for part in path.items] for path in section.paths]}
                for section in data.maps[self.own]
            ]
        return record

    async def _review_part(self, data, items, rows, sources, owners, round_number):
        withdrawals = {item.number for item in data.withdrawn_recommendations}
        records = []
        for item in items:
            record = self._review_item(data, item, rows[item.row_number], sources, owners)
            if item.number in withdrawals:
                record["withdrawal"] = True
            records.append(record)
        try:
            result = await self._call(
                "review", {"round_number": round_number, "recommendations": records}, ReviewAnswer,
                recommendations=tuple((r.number, r.version) for r in items),
                reason="revision" if round_number > 1 else "initial", round_number=round_number,
            )
        except ModelError as error:
            if error.code == "context_length" and error.call_id is None and len(items) > 1:
                disputed = []
                for part in _parts(items):
                    disputed.extend(await self._review_part(data, part, rows, sources, owners, round_number))
                return disputed
            for item in items:
                item.skip_reason = error.code
            self._save(data)
            return []
        decisions = defaultdict(list)
        for entry in result.output.decisions:
            decisions[entry.number].append(entry.objection)
        disputed = []
        for item in items:
            answers = decisions[item.number]
            if len(answers) != 1 or (answers[0] is not None and not answers[0].strip()):
                item.skip_reason = "нет однозначного решения"
                continue
            item.objection = answers[0]
            item.last_reviewed_version = item.version
            item.review_call_id = result.call_id
            item.skip_reason = None
            item.author_decision = None
            item.decision = item.status = "принята" if item.objection is None else "замечание"
            item.review_history.append(ReviewRound(
                round_number=round_number, version=item.version, review_call_id=result.call_id,
                objection=item.objection, advice=Advice.model_validate(item.model_dump()),
                withdrawal=item.number in withdrawals,
            ))
            if item.objection:
                disputed.append(item)
        self._save(data)
        return disputed

    async def _revise(self, data, items, rows, sources, owners, round_number):
        final = round_number == 3
        records = []
        for item in items:
            record = self._revision_item(data, item, rows[item.row_number], sources)
            record["objection"] = item.objection
            if len(item.review_history) > 1:
                record["previous_review"] = item.review_history[-2].model_dump(mode="json")
            if item.review_history[-1].withdrawal:
                record["withdrawal"] = True
            records.append(record)
        try:
            result = await self._call(
                "revise", {"round_number": round_number, "final_round": final, "recommendations": records}, ReviseAnswer,
                recommendations=tuple((r.number, r.version) for r in items), reason="revision",
                competitors=tuple(dict.fromkeys(item.competitor for item in items)), round_number=round_number,
            )
        except ModelError as error:
            for item in items:
                item.skip_reason = error.code
            self._save(data)
            return []
        revisions = defaultdict(list)
        for revision in result.output.revisions:
            revisions[revision.number].append(revision)
        pending = []
        for item, record in zip(items, records, strict=True):
            answers = revisions[item.number]
            if len(answers) != 1:
                item.skip_reason = "нет однозначного решения автора"
                continue
            visible = {key: sources[key] for key in record["observations"]}
            try:
                self._record_revision(data, item, answers[0], result.call_id, rows[item.row_number], visible, owners, final)
            except ValueError as error:
                item.skip_reason = str(error)
                continue
            if not final:
                pending.append(item)
        self._save(data)
        return pending

    def _record_revision(self, data, item, revision, call_id, row, visible, owners, final):
        draft, keep, withdraw = revision.advice, revision.keep, revision.withdraw
        if sum(value is not None for value in (draft, keep, withdraw)) != 1:
            raise ValueError("нет однозначного решения автора")
        review = item.review_history[-1]
        if withdraw is not None:
            reason = withdraw.strip()
            if not reason:
                raise ValueError("нет объяснения снятия совета")
            if not review.withdrawal:
                data.recommendations.remove(item)
                data.withdrawn_recommendations.append(item)
            response = AuthorResponse(action="withdraw", call_id=call_id, reason=reason)
        elif keep is not None:
            reason = keep.reason.strip()
            evidence_ids = list(dict.fromkeys(keep.evidence_ids))
            if not reason or not evidence_ids or set(evidence_ids) - visible.keys():
                raise ValueError("нет проверяемого основания оставить совет")
            item.author_decision = AuthorDecision(
                version=item.version, call_id=call_id, reason=reason, evidence_ids=evidence_ids,
            )
            if final:
                item.status = "оставлена автором"
            response = AuthorResponse(action="keep", call_id=call_id, reason=reason, evidence_ids=evidence_ids)
        else:
            advice = self._advice(draft, row, visible, owners)
            if draft.row_number != item.row_number or advice.competitor != item.competitor or advice == review.advice:
                raise ValueError("нет подтверждённого изменения")
            for key, value in advice.model_dump().items():
                setattr(item, key, value)
            item.links = self._links(advice, visible)
            item.version += 1
            item.status = "исправлена автором" if final else "не проверена"
            response = AuthorResponse(
                action="revise", call_id=call_id, reason=(revision.reason or "").strip() or None,
                evidence_ids=advice.evidence_ids, advice=advice, result_version=item.version,
            )
        if review.withdrawal and withdraw is None:
            data.withdrawn_recommendations.remove(item)
            data.recommendations.append(item)
            data.recommendations.sort(key=lambda current: current.number)
        review.author_response = response
        item.author_call_ids.append(call_id)
        item.skip_reason = None
