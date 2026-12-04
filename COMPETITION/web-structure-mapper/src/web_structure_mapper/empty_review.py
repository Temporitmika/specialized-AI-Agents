"""Reviews the absence of recommendations for comparison rows and records each side’s decision."""

from .model_schemas import (
    AuthorResponse,
    EmptyReviewRound,
    Recommendation,
    ReviewAnswer,
    ReviewRound,
    ReviseAnswer,
)
from .openrouter import ModelError


def _packet(rows, sources, aliases, coverage, previous=None, *, brief=False):
    observations = {}
    records = []
    for row in rows:
        cells = {}
        for site, cell in row.cells.items():
            if cell.status == "не сопоставлено" and not (cell.section_ids or cell.evidence_ids):
                continue
            keys = dict.fromkeys([*cell.section_ids, *cell.evidence_ids])
            selected = [key for key in keys if key in sources][:1 if brief else 3]
            cells[site] = {"status": cell.status, "evidence_ids": [aliases[key] for key in selected]}
            for key in selected:
                obs = sources[key]
                value = {"label": obs.label, "url": obs.target_url or obs.source_url, "location": obs.location}
                if not brief and obs.excerpt:
                    value["excerpt"] = obs.excerpt[:160]
                observations[aliases[key]] = value
        records.append({"number": row.number, "purpose": row.purpose, "cells": cells})
    result = {"rows": records, "observations": observations, "coverage": coverage}
    if previous:
        result["previous_round"] = previous
    return result


def _row_evidence(packet, number):
    return {
        key for row in packet["rows"] if row["number"] == number
        for cell in row["cells"].values() for key in cell["evidence_ids"]
    }


def _decode(keys, valid, original):
    if not keys or not set(keys) <= valid:
        raise ValueError("Нет проверяемых оснований в указанной строке сравнения")
    return [original[key] for key in dict.fromkeys(keys)]


async def _review_absence(phases, candidates, sources, aliases, original, coverage, previous, number):
    packet = _packet(candidates, sources, aliases, coverage, previous)
    payload = {"round_number": number, "recommendations": [], "empty_result": packet}
    try:
        response = await phases._call("review", payload, ReviewAnswer, round_number=number)
    except ModelError as error:
        if error.code != "context_length" or error.call_id is not None or previous:
            raise
        packet = _packet(candidates, sources, aliases, coverage, brief=True)
        payload["empty_result"] = packet
        response = await phases._call("review", payload, ReviewAnswer, round_number=number)
    decision = response.output.empty_result
    if decision is None or response.output.decisions:
        raise ValueError("Нет однозначной рецензии пустого результата")
    if decision.objection is None:
        if decision.row_number is not None or decision.evidence_ids:
            raise ValueError("Принятию пустого результата противоречат указанные основания замечания")
        return EmptyReviewRound(round_number=number, review_call_id=response.call_id, review=decision)
    if not decision.objection.strip() or decision.row_number not in {row.number for row in candidates}:
        raise ValueError("Замечание к пустому результату не связано со строкой сравнения")
    cited = _decode(decision.evidence_ids, _row_evidence(packet, decision.row_number), original)
    return EmptyReviewRound(round_number=number, review_call_id=response.call_id,
                              review=decision.model_copy(update={"evidence_ids": cited}))


def _new_recommendation(phases, record, result, row, valid, original, sources, owners, action, reasons):
    draft = action.advice
    if draft.row_number != row.number:
        raise ValueError("Совет автора относится к другой строке сравнения")
    ids = _decode(draft.evidence_ids, valid, original)
    visible = {original[key]: sources[original[key]] for key in valid}
    advice = phases._advice(draft.model_copy(update={"evidence_ids": ids}), row, visible, owners)
    record.author_response = action.model_copy(update={"advice": advice, "evidence_ids": reasons})
    # The reviewed work was empty. The first recommendation version appeared only in the author’s response.
    history = ReviewRound(
        round_number=record.round_number, version=0, review_call_id=record.review_call_id,
        objection=record.review.objection,
        author_response=AuthorResponse(action="revise", call_id=result.call_id, reason=action.reason,
                                      evidence_ids=reasons, advice=advice, result_version=1),
    )
    return Recommendation(
        **advice.model_dump(), number=1, links=phases._links(advice, visible),
        author_call_ids=[result.call_id], review_history=[history], last_reviewed_version=0,
        decision="замечание", objection=record.review.objection, review_call_id=record.review_call_id,
        status="исправлена автором" if record.round_number == 3 else "не проверена",
    )


async def review_empty_result(phases, data, rows, sources, owners):
    """Reviews an empty result and passes any resulting recommendation to the remaining rounds."""
    if data.empty_result_history or any(limit.phase == "review" for limit in data.limitations):
        return [], 0
    aliases = {key: str(number) for number, key in enumerate(sources, 1)}
    original = {alias: key for key, alias in aliases.items()}
    coverage = {crawl.site: {"pages_read": crawl.pages_read, "stop_reason": crawl.stop_reason,
                             "unchecked_branches": len(crawl.unchecked_branches)}
                for crawl in data.crawls}
    candidates = list(rows.values())
    previous = None
    stage = "review"
    try:
        for number in range(1, 4):
            stage = "review"
            record = await _review_absence(phases, candidates, sources, aliases, original, coverage, previous, number)
            data.empty_result_history.append(record)
            phases._save(data)
            decision = record.review
            if decision.objection is None:
                return [], number

            stage = "revise"
            row = rows[decision.row_number]
            candidates = [row]
            packet = _packet(candidates, sources, aliases, coverage, previous)
            packet.update(decision.model_dump(), evidence_ids=[aliases[key] for key in decision.evidence_ids])
            result = await phases._call(
                stage, {"round_number": number, "final_round": number == 3,
                        "recommendations": [], "empty_result": packet},
                ReviseAnswer, round_number=number, competitors=tuple(phases.sites[1:]), reason="revision",
            )
            action = result.output.empty_result
            if action is None or result.output.revisions or not action.reason.strip():
                raise ValueError("Нет обоснованного ответа автора на замечание к пустому результату")
            valid = _row_evidence(packet, row.number)
            reasons = _decode(action.evidence_ids, valid, original)
            record.author_call_id = result.call_id
            if action.advice is None:
                record.author_response = action.model_copy(update={"evidence_ids": reasons})
                phases._save(data)
                previous = {"row_number": row.number, "objection": decision.objection,
                            "reason": action.reason, "evidence_ids": action.evidence_ids,
                            "objection_evidence_ids": packet["evidence_ids"]}
                continue
            item = _new_recommendation(phases, record, result, row, valid, original, sources, owners, action, reasons)
            data.recommendations.append(item)
            phases._save(data)
            return [item], number
    except (ModelError, ValueError) as error:
        reason = error.code if isinstance(error, ModelError) else str(error)
        phases._limit(data, stage, phases.sites, reason, [])
    return [], 3
