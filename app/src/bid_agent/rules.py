"""Deterministic verification rules, anti-copy-paste guard, and incremental recalculation."""

from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from typing import Optional

from .judge import check_judgement, relevant_facts
from .periods import UNIT_ZH, to_months, warranty_periods
from .proofs import PROOF_LABELS_ZH, fact_content, fact_text, mentions_model, model_tokens, provides
from .models import (
    CheckIssue,
    CompanyFact,
    ProjectState,
    RequirementItem,
    ResponseRow,
    RowStatus,
    SourceStatus,
)

MATERIAL_LABELS_ZH = {
    "contract": "项目合同",
    "acceptance": "项目验收报告",
    "first_invoice": "首款发票",
    "invoice_lookup": "发票查验结果打印件（盖章）",
    "enterprise_warranty_authorization": "企业授权质保承诺函",
}


def compute_copy_paste_similarity(tender_text: str, response_text: str) -> float:
    """Detect verbatim copying of tender text into bidder response (HN-R051 rejection risk!)."""
    a = re.sub(r"\s+", "", tender_text or "")
    b = re.sub(r"\s+", "", response_text or "")
    if not a or not b:
        return 0.0
    # Strip leading numbering like "1）" / "3）▲"
    a = re.sub(r"^[0-9一二三四五六七八九十]+[)）\.、]\s*[▲★]?", "", a)
    b = re.sub(r"^[0-9一二三四五六七八九十]+[)）\.、]\s*[▲★]?", "", b)
    if not a or not b:
        return 0.0
    return round(SequenceMatcher(None, a, b).ratio(), 3)


BID_MODEL_MISSING = "BID_MODEL_MISSING"

# Fields added after projects were first stored: left out of the hash while unset, so a saved
# confirmation does not go stale just because the schema grew.
_LATER_FACT_FIELDS = ("source_page", "source_bbox", "source_kind", "ocr_warnings", "retrieval_score")


def _hashable_fact(f: CompanyFact) -> dict:
    d = f.model_dump(exclude={"updated_at"})
    for k in _LATER_FACT_FIELDS:
        if not d.get(k):
            d.pop(k, None)
    return d


def compute_evidence_hash(facts: list[CompanyFact]) -> str:
    payload = [_hashable_fact(f) for f in sorted(facts, key=lambda x: x.fact_id)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def compute_response_hash(row: ResponseRow) -> str:
    payload = {
        "user_response": row.user_response.strip(),
        "deviation": row.deviation,
        "deviation_note": row.deviation_note,
        "product_model": row.product_model,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def match_facts_for_requirement(req: RequirementItem, facts: dict[str, CompanyFact]) -> list[CompanyFact]:
    matched = [f for f in facts.values() if req.req_id in f.target_req_ids]
    # Latest version last; within a version the closest retrieved excerpt last (it is the primary).
    return sorted(matched, key=lambda x: (x.doc_version, x.retrieval_score or 0.0, x.fact_id))


def default_deviation_label(template_id: str, kind: str) -> str:
    """Template-aware deviation label (HN-F02 uses 无偏差/正偏差/负偏差; SX-F01 uses 响应/正偏离/负偏离)."""
    if template_id == "SX-F01":
        return {"none": "响应", "positive": "正偏离", "negative": "负偏离", "pending": "待补充"}.get(kind, "待补充")
    return {"none": "无偏差", "positive": "正偏差", "negative": "负偏差", "pending": "待补充"}.get(kind, "待补充")


NOTE_MISMATCH_PENDING = "存在型号/主体/参数不一致，待补件或人工确认是否填负偏差"
NOTE_MISSING_PENDING = "缺少企业佐证资料，不得自动标注无偏差"
NOTE_REVIEW_PENDING = "存在待确认条件、OCR警示或资料变更，请人工复核"
_PENDING_SUFFIX = "（待人工最终确认）"


def finalize_deviation_note(note: str, *, is_negative: bool) -> str:
    """Turn workflow placeholder notes into submission-ready wording at human confirmation.

    Placeholders such as "（待人工最终确认）" or "请人工复核" are prompts for the reviewer, not text that
    belongs in a signed bid document. Free text typed by the reviewer is kept untouched.
    """
    parts = [p.strip() for p in (note or "").split("｜") if p.strip()]
    out: list[str] = []
    for part in parts:
        if part == NOTE_REVIEW_PENDING:
            continue
        if part == NOTE_MISMATCH_PENDING:
            if is_negative:
                out.append("所投产品型号/主体/参数与本项要求不一致，如实申报负偏差")
            continue
        if part == NOTE_MISSING_PENDING:
            if is_negative:
                out.append("暂无企业佐证资料证明满足本项要求，如实申报负偏差")
            continue
        if part.endswith(_PENDING_SUFFIX):
            part = part[: -len(_PENDING_SUFFIX)].rstrip()
        out.append(part)
    return "｜".join(out)


LLM_DECLINE_MARKER = "【事实不足】"
# A refusal says it cannot *draft* ("无法基于…起草该响应", "我无法按该要求起草") or that the facts cannot *support*
# the item ("现有企业事实不足以支撑…"). A bid response may itself start with "不能/无法…" when the requirement is a
# prohibition ("不能对已结算单据进行二次修改"), so a leading negation alone is not a refusal.
_DECLINE_DRAFTING_RE = re.compile(
    r"(?:无法|不能|难以|不宜)[^。；;！!]{0,12}?(?:起草|生成|撰写|编写|形成|给出)"
    r"(?:[^。；;，,！!\s]{0,8}?(?:响应|草稿|答复|应答)|(?=[。；;，,！!]|$))"
)
_DECLINE_SUPPORT_RE = re.compile(r"(?:事实|资料|材料|证据|依据)[^。；;！!]{0,10}?(?:不足以|无法|不能)(?:支撑|支持|证明)")
_DECLINE_APOLOGY_RE = re.compile(r"^(?:很|非常)?抱歉")


def is_llm_declined_draft(text: Optional[str]) -> bool:
    """True when the model answered "the facts are not enough" instead of writing a bid response.

    Only the first sentence is inspected: a real response that honestly notes a gap later on stays a response.
    Such text is the model's (often correct) judgement, but it must never be used as the bid response itself.
    """
    s = (text or "").strip()
    if s.startswith(LLM_DECLINE_MARKER) or _DECLINE_APOLOGY_RE.match(s):
        return True
    head = re.split(r"[。！!\n]", s, maxsplit=1)[0][:80]
    return bool(_DECLINE_DRAFTING_RE.search(head) or _DECLINE_SUPPORT_RE.search(head))


_MODEL_TOKEN_RE = re.compile(r"[A-Za-z]{2,8}-[A-Za-z0-9]+(?:-[A-Za-z0-9\.]+)*")


def _model_tokens(text: str) -> set[str]:
    """Whole model-like identifiers (XH-YB-V3.2, ZJ-2025-001); a sentence-final '.' is not part of the token."""
    return {t.rstrip(".") for t in _MODEL_TOKEN_RE.findall(text or "")}


# Clauses whose generic "证明材料" are about the offered goods, not the company's 业绩/人员/资质.
_PRODUCT_CLAUSE = re.compile(r"所投|设备|产品|型号|参数|货物|整机|规格|彩页")
_NON_PRODUCT_PROOF = re.compile(r"业绩|合同|人员|社保|职称|资质|财务|信用|中标通知")


def _norm_model(s: str) -> str:
    return re.sub(r"\s+", "", s or "").casefold()


def _fact_text(f: CompanyFact) -> str:
    return " ".join(
        str(x or "")
        for x in (f.raw_excerpt, f.actual_response_spec, f.summary, f.evidence_page_hint, f.doc_name, f.product_model)
    )


def draft_facts(state: ProjectState, req: RequirementItem, matched_facts: list[CompanyFact]) -> list[CompanyFact]:
    """The excerpts handed to the drafting model. On an uploaded tender with a bid model, once some material names
    that model, excerpts naming only other models are left out: a response must not offer another model's figures."""
    bid_model = (state.product_model or "").strip()
    if req.origin != "uploaded_pdf" or not bid_model:
        return matched_facts

    def names_bid(f: CompanyFact) -> bool:
        return mentions_model(fact_text(f), bid_model) or (
            f.model_explicit and _norm_model(f.product_model) == _norm_model(bid_model)
        )

    def names_other(f: CompanyFact) -> bool:
        return any(_norm_model(m) != _norm_model(bid_model) for m in model_tokens(fact_content(f), ignore=req.raw_text))

    if not any(names_bid(f) for f in matched_facts):
        return matched_facts
    return [f for f in matched_facts if names_bid(f) or not names_other(f)]


def evaluate_row(
    state: ProjectState,
    row: ResponseRow,
    req: RequirementItem,
    matched_facts: list[CompanyFact],
    *,
    llm_draft: Optional[str] = None,
    llm_model_name: Optional[str] = None,
) -> ResponseRow:
    """Evaluate a single response row with strict deterministic rules.

    Core invariants (from roadmap state_rules):
    1. Missing required material -> `missing_material` (distinct from mismatch!).
    2. Present material with wrong actor/model/numeric threshold -> `mismatch` (NOT missing!).
    3. Ambiguous condition, unverified source, OCR l/1 warning, or invalidated old confirmation -> `needs_review`.
    4. Never auto-fill "无偏差" when evidence is missing or unconfirmed.
    5. Preserve untouched human edits; invalidate old confirmation when backing evidence hash changes.
    """
    issues: list[CheckIssue] = []
    evidence_hash = compute_evidence_hash(matched_facts)
    evidence_changed = bool(row.confirmed_evidence_hash and row.confirmed_evidence_hash != evidence_hash)

    row.judgement_check = {}
    row.matched_fact_ids = [f.fact_id for f in matched_facts]
    row.fact_versions = {f.fact_id: f.doc_version for f in matched_facts}
    row.is_triangle = req.is_triangle
    row.is_mandatory = req.is_mandatory

    # 1. Source provenance & OCR warning checks
    if req.source_status == SourceStatus.UNVERIFIED_SOURCE:
        issues.append(
            CheckIssue(
                code="UNVERIFIED_SOURCE",
                severity="high",
                category="needs_review",
                message="该条款未绑定到已核验的招标原文OCR区域，需人工核对来源页码。",
                suggested_action="核对招标原文页码并重新绑定区域ID",
            )
        )
    elif req.source_status == SourceStatus.OCR_WARNING:
        issues.append(
            CheckIssue(
                code="OCR_SUSPICION",
                severity="high",
                category="ocr_warning",
                message="; ".join(req.source_binding_notes) or "OCR原文存在疑似字符/单位识别误差（如 l/1），请核对PDF原件。",
                suggested_action="点击右侧原件裁图核对真实指标后再确认",
            )
        )

    # 1b. Company evidence read by OCR with an unresolved recognition problem: the excerpt may be wrong.
    for f in matched_facts:
        if f.ocr_warnings:
            issues.append(
                CheckIssue(
                    code="COMPANY_OCR_WARNING",
                    severity="high",
                    category="ocr_warning",
                    message=f"企业资料《{f.doc_name}》{f.evidence_page_hint}的 OCR 识别存疑：{'；'.join(f.ocr_warnings)[:160]}",
                    suggested_action="打开企业资料原件对应页核对后再确认",
                )
            )

    # 2. Missing enterprise material check
    has_missing_material = False
    has_mismatch = False
    has_ambiguous = False
    # Matched material the rules do not count for this clause; the judge raises no mismatch from it.
    discounted: frozenset[str] = frozenset()

    if not matched_facts:
        has_missing_material = True
        missing_hint = ""
        if req.required_materials:
            labels = [MATERIAL_LABELS_ZH.get(m) or PROOF_LABELS_ZH.get(m, m) for m in req.required_materials]
            missing_hint = f"（需提供：{'、'.join(labels)}）"
        issues.append(
            CheckIssue(
                code="MISSING_EVIDENCE",
                severity="high",
                category="missing_material",
                message=f"缺少对应企业产品参数或证明材料{missing_hint}，严禁自动填写“无偏差”。",
                suggested_action="上传补充材料包或由企业授权录入真实承诺",
            )
        )
    else:
        primary = matched_facts[-1]
        # 2a. Required material bundle check (e.g. HN-R040 4-piece performance bundle!)
        if req.required_materials:
            provided = set()
            for f in matched_facts:
                provided.update(f.material_types)
            # Only apply strict bundle check for known proof bundles (avoid free-text labels)
            strict_required = [m for m in req.required_materials if m in MATERIAL_LABELS_ZH]
            if strict_required:
                # Special case: enterprise_warranty_authorization satisfied by extra_metrics
                if strict_required == ["enterprise_warranty_authorization"]:
                    if not primary.extra_metrics.get("authorized_by_company"):
                        has_missing_material = True
                        issues.append(
                            CheckIssue(
                                code="MISSING_WARRANTY_AUTH",
                                severity="high",
                                category="missing_material",
                                message="缺少企业正式授权的延长质保承诺函，不得擅自承诺加分质保年限。",
                                suggested_action="补充经企业授权签章的延长质保承诺函",
                            )
                        )
                else:
                    missing_items = [m for m in strict_required if m not in provided]
                    if missing_items:
                        has_missing_material = True
                        missing_zh = "、".join(MATERIAL_LABELS_ZH[m] for m in missing_items)
                        provided_zh = "、".join(MATERIAL_LABELS_ZH.get(m, m) for m in sorted(provided)) or "无"
                        issues.append(
                            CheckIssue(
                                code="INCOMPLETE_PROOF_BUNDLE",
                                severity="high",
                                category="missing_material",
                                message=f"证明材料组合不齐：已有【{provided_zh}】，缺少【{missing_zh}】。",
                                suggested_action=f"补传缺失的{missing_zh}后触发局部重核",
                            )
                        )

        # 2b. Actor role check (bidder vs affiliate — HN-R039!)
        if req.actor_role == "bidder_exact" and primary.actor_role != "bidder":
            has_mismatch = True
            issues.append(
                CheckIssue(
                    code="ACTOR_ROLE_MISMATCH",
                    severity="high",
                    category="mismatch",
                    message=(
                        f"主体角色不符：当前材料权利人为“{primary.actor_name}”（角色：{primary.actor_role}），"
                        f"但条款要求与投标人“{state.bidder_name}”本体一致，不可用关联公司替代。"
                    ),
                    suggested_action="替换为投标人本体名下的有效证书，或如实申报无法得分",
                )
            )

        # 2c. Product model consistency check (HN-T024 V2.0 vs V3.2!)
        if (
            state.template_id == "HN-F02"
            and req.origin == "technical_inventory"
            and state.product_model
            and primary.product_model
            and primary.product_model != state.product_model
        ):
            has_mismatch = True
            issues.append(
                CheckIssue(
                    code="PRODUCT_MODEL_MISMATCH",
                    severity="high",
                    category="mismatch",
                    message=(
                        f"产品型号不一致：当前归档资料为旧型号【{primary.product_model}】，"
                        f"与本项目所投型号【{state.product_model}】不符（已提供材料但不匹配，非未上传）。"
                    ),
                    suggested_action=f"补传所投型号 {state.product_model} 对应的真实参数与检测证明",
                )
            )

        # 2c'. Uploaded tenders: the proof documents the clause asks for, and the model printed on them.
        if req.origin == "uploaded_pdf":
            proof_kinds = [m for m in req.required_materials if m in PROOF_LABELS_ZH]
            absent = [k for k in proof_kinds if not any(provides(f, k) for f in matched_facts)]
            if absent:
                has_missing_material = True
                absent_zh = "、".join(PROOF_LABELS_ZH[k] for k in absent)
                issues.append(
                    CheckIssue(
                        code="MISSING_PROOF_DOC",
                        severity="high",
                        category="missing_material",
                        message=f"条款要求提供【{absent_zh}】，已匹配的企业资料中未见该证明，不得按“无偏差”确认。",
                        suggested_action=f"补传{absent_zh}（注明名称、编号、页码）后触发局部重核，或如实申报负偏离",
                    )
                )
            bid_model = (state.product_model or "").strip()
            if bid_model:
                doc_rank = {d.doc_id: d.version for d in state.docs}

                def names_bid(f: CompanyFact) -> bool:
                    return mentions_model(fact_text(f), bid_model) or (
                        f.model_explicit and _norm_model(f.product_model) == _norm_model(bid_model)
                    )

                def other_models(f: CompanyFact) -> set[str]:
                    found = model_tokens(fact_content(f), ignore=req.raw_text)
                    if f.model_explicit and f.product_model and _norm_model(f.product_model) != _norm_model(bid_model):
                        found |= model_tokens(f.product_model, ignore=req.raw_text)
                    return found

                def superseded(old: CompanyFact) -> bool:
                    # A later upload naming the bid model and carrying the same proofs replaces the old-model
                    # material; within one upload both stay, since that is the mismatch itself.
                    old_rank = doc_rank.get(old.doc_id, 0)
                    old_kinds = [k for k in proof_kinds if provides(old, k)]
                    return any(
                        doc_rank.get(g.doc_id, 0) > old_rank
                        and names_bid(g)
                        and all(provides(g, k) for k in old_kinds)
                        for g in matched_facts
                    )

                relevant = {f.fact_id for f in relevant_facts(req, matched_facts)}

                def is_evidence(f: CompanyFact) -> bool:
                    # A loosely retrieved neighbour (a brochure line about another product) is context, not
                    # the proof: only the best excerpt and excerpts that carry a required proof are judged.
                    # Material giving no figure in the clause's unit (a dB report for a lm clause) is not its proof.
                    return f.fact_id in relevant and (
                        f.retrieval_score is None
                        or f is matched_facts[-1]
                        or any(provides(f, k) for k in proof_kinds)
                    )

                for f in matched_facts:
                    others = other_models(f) if is_evidence(f) else set()
                    if others and not names_bid(f) and not superseded(f):
                        has_mismatch = True
                        issues.append(
                            CheckIssue(
                                code="PRODUCT_MODEL_MISMATCH",
                                severity="high",
                                category="mismatch",
                                message=(
                                    f"证明材料型号不一致：《{f.doc_name}》载明型号【{'、'.join(sorted(others))}】，"
                                    f"与本项目所投型号【{bid_model}】不符（已提供材料但型号对不上，非未上传）。"
                                ),
                                suggested_action=f"补传所投型号 {bid_model} 对应的证明材料，或更正所投型号",
                            )
                        )
                        break
                discounted = frozenset(f.fact_id for f in matched_facts if f.fact_id not in relevant or superseded(f))
            # A product proof (检测报告; 彩页等证明材料 of the offered goods) must name a model when the bid is
            # for a modelled product. Certificates, letters and 业绩/人员 proofs are about the company or staff.
            product_proofs = [k for k in ("test_report",) if k in proof_kinds and k not in absent]
            if (
                "proof" in proof_kinds
                and "proof" not in absent
                and _PRODUCT_CLAUSE.search(req.raw_text or "")
                and not _NON_PRODUCT_PROOF.search(req.raw_text or "")
            ):
                product_proofs.append("proof")
            # No 所投型号 on file: a clause whose proof is about the offered goods cannot be checked at all.
            # Skipping the model checks silently would let a wrong-model report pass, so say so and block.
            wants_product_proof = "test_report" in proof_kinds or (
                "proof" in proof_kinds
                and _PRODUCT_CLAUSE.search(req.raw_text or "")
                and not _NON_PRODUCT_PROOF.search(req.raw_text or "")
            )
            if not bid_model and (wants_product_proof or any(f.model_explicit for f in matched_facts)):
                has_missing_material = True
                issues.append(
                    CheckIssue(
                        code=BID_MODEL_MISSING,
                        severity="high",
                        category="missing_material",
                        message="未填写所投型号：本条的证明材料须与所投产品型号核对，当前无法判断材料是否属于所投产品。",
                        suggested_action="在项目顶部填写所投型号，系统会自动重新核对全部条款",
                    )
                )
            if bid_model and product_proofs:
                reports = [f for f in matched_facts if any(provides(f, k) for k in product_proofs)]
                if not any(names_bid(f) or other_models(f) for f in reports):
                    has_missing_material = True
                    issues.append(
                        CheckIssue(
                            code="PROOF_WITHOUT_MODEL",
                            severity="high",
                            category="missing_material",
                            message="检测报告/证明材料未载明产品型号，无法证明所投产品满足该条款（评审会按证明材料无效处理）。",
                            suggested_action=f"补传载明所投型号 {bid_model} 的证明材料，或在资料中注明其对应的产品型号",
                        )
                    )

        # 2d. Numeric / unit / warranty tier rule checks
        if req.numeric_spec:
            spec = req.numeric_spec
            target_val = float(spec["value"])
            target_unit = spec.get("unit", "")
            label = spec.get("label", "")
            # The latest matched fact that states a figure: a later 承诺函 without one must not hide it.
            num_fact = next((f for f in reversed(matched_facts) if f.metric_value is not None), None)

            if num_fact is None:
                has_missing_material = True
                issues.append(
                    CheckIssue(
                        code="NUMERIC_VALUE_MISSING",
                        severity="high",
                        category="missing_material",
                        message=f"企业资料未载明可核对的数值指标（{label}），不得默认判定为满足。",
                        suggested_action="补充包含明确数值与单位的企业资料后重新核验",
                    )
                )
            else:
                actual_val = float(num_fact.metric_value)
                actual_unit = num_fact.metric_unit or ""
                is_period = target_unit in {"months", "years"}
                # Every period the source text states (整机1年、核心部件5年 → 1, 5), plus the parsed figure.
                # Only raw_excerpt: a summary may quote the tender's own figure ("低于招标要求36个月").
                stated = list(warranty_periods(num_fact.raw_excerpt or "")) if is_period else []
                if (actual_val, actual_unit) not in [(float(v), u) for v, u in stated]:
                    stated.append((actual_val, actual_unit))
                if is_period:
                    scale = 12.0 if target_unit == "years" else 1.0
                    have = [to_months(v, u) / scale if u in {"months", "years"} else float(v) for v, u in stated]
                else:
                    have = [float(v) for v, _ in stated]
                need_hi = target_val
                need_lo = float(spec.get("min_value", target_val))
                shown_have = "、".join(dict.fromkeys(f"{v:g}{UNIT_ZH.get(u, u)}" for v, u in stated))

                if spec.get("op") == ">=" and max(have) < need_lo:
                    has_mismatch = True
                    extra_tip = ""
                    if spec.get("metric") == "extended_warranty_years":
                        extra_tip = "（注意：4/5/6年分别对应1/2/3分，不可将3年混同为6年满分）"
                    issues.append(
                        CheckIssue(
                            code="NUMERIC_THRESHOLD_MISMATCH",
                            severity="high",
                            category="mismatch",
                            message=(
                                f"数值不满足要求（{label}）：要求≥{spec['value']}{UNIT_ZH.get(target_unit, target_unit)}，"
                                f"当前企业资料仅载明 {shown_have}{extra_tip}。"
                            ),
                            suggested_action="补充专项授权承诺或如实标注负偏差",
                        )
                    )
                elif spec.get("op") == ">=" and min(have) < need_hi:
                    # Several periods on one side or both (整机/核心部件): which figure answers which
                    # part needs a person, but it must not pass silently.
                    has_ambiguous = True
                    issues.append(
                        CheckIssue(
                            code="NUMERIC_NEEDS_REVIEW",
                            severity="medium",
                            category="needs_review",
                            message=(
                                f"条款或企业资料含多个期限（{label}；企业资料载明 {shown_have}），"
                                "需逐项核对每个部件的期限是否达标。"
                            ),
                            suggested_action="逐项核对整机与各部件的期限后填写复核备注",
                        )
                    )

        # 2d'. MiniCPM's quoted judgement of model and figure, accepted only as far as the rules can verify it.
        judge_issues, row.judgement_check = check_judgement(
            row.evidence_judgement,
            req,
            matched_facts,
            (state.product_model or "").strip(),
            existing_codes={i.code for i in issues},
            discounted_fact_ids=discounted,
        )
        for issue in judge_issues:
            if issue.category == "mismatch":
                has_mismatch = True
            else:
                has_ambiguous = True
        issues.extend(judge_issues)

        # 2e. Ambiguous condition / scope check (e.g., HN-T049 WeChat vs Enterprise WeChat!)
        if "条件依赖" in (primary.scope or "") or "待与采购人确认" in (primary.actual_response_spec or ""):
            has_ambiguous = True
            issues.append(
                CheckIssue(
                    code="AMBIGUOUS_CONDITION",
                    severity="medium",
                    category="needs_review",
                    message=f"适用条件待确认：{primary.scope}。现有资料说明需依赖采购人提供接口，需人工确认是否构成偏差。",
                    suggested_action="与售前/采购人核实接口条件后手动确认响应与偏差状态",
                )
            )

    # 3. Build model draft strictly from verified facts (NEVER invent capability when missing!)
    if llm_draft and is_llm_declined_draft(llm_draft):
        reason = llm_draft.strip().removeprefix(LLM_DECLINE_MARKER).strip()
        issues.append(
            CheckIssue(
                code="LLM_DECLINED_INSUFFICIENT_FACTS",
                severity="medium",
                category="needs_review",
                message=f"本地模型判断现有企业事实不足以支撑该项响应，未采用其输出作为投标文本。模型说明：{reason[:160]}",
                suggested_action="补充该项的具体功能/参数证明材料，或人工核实后改写响应与偏差",
            )
        )
        if llm_model_name:
            row.last_updated_by_model = llm_model_name
        llm_draft = None
        if matched_facts:
            primary = matched_facts[-1]
            row.model_draft = primary.actual_response_spec or primary.summary
        else:
            row.model_draft = ""
    elif llm_draft:
        row.model_draft = llm_draft
        if llm_model_name:
            row.last_updated_by_model = llm_model_name
    elif matched_facts:
        primary = matched_facts[-1]
        row.model_draft = primary.actual_response_spec or primary.summary
        row.last_updated_by_model = llm_model_name or "deterministic_rule_engine"
    else:
        row.model_draft = ""

    # Evidence note (for workspace & SX-F01 column 8)
    if matched_facts:
        hints = [f"{f.doc_name}({f.evidence_page_hint})" for f in matched_facts if f.evidence_page_hint]
        row.evidence_note = "；".join(dict.fromkeys(hints))
    else:
        row.evidence_note = "待补充企业佐证资料"

    # Update user_response ONLY if user has NOT manually edited it
    if not row.user_edited:
        if matched_facts and not has_missing_material and not has_mismatch:
            row.user_response = row.model_draft
        elif not matched_facts:
            row.user_response = ""
        else:
            # Show factual current status, NOT fake compliance
            row.user_response = row.model_draft

    # 4. Anti-copy-paste guard (HN-R051!) & LLM draft model-drift guard
    effective_resp = row.user_response or row.model_draft
    sim = compute_copy_paste_similarity(req.raw_text, effective_resp)
    row.copy_paste_similarity = sim
    if effective_resp and sim >= 0.85:
        issues.append(
            CheckIssue(
                code="COPY_PASTE_RISK",
                severity="high",
                category="copy_paste",
                message=f"投标响应与招标原文高度雷同（相似度 {sim:.0%}），按第51页注存在“照抄主要技术指标按无效投标处理”风险！",
                suggested_action="改写为所投产品的真实参数、模块名称与实测指标",
            )
        )

    if effective_resp and matched_facts:
        expected_models = {f.product_model for f in matched_facts if f.product_model}
        expected_prefixes = {m.split("-")[0] for m in expected_models if "-" in m}
        mentioned_models = _model_tokens(effective_resp)
        # Whole identifiers quoted from the evidence (e.g. report no. ZJ-2025-001) are not drift; a truncated model
        # such as XH-YB-V3 is still drift even though it is a substring of XH-YB-V3.2.
        evidence_tokens = _model_tokens(" ".join(_fact_text(f) for f in matched_facts))
        drifted = [
            m
            for m in sorted(mentioned_models)
            if expected_models
            and m not in expected_models
            and m not in evidence_tokens
            and m != req.req_id
            and not re.match(r"^(?:HN|SX|UP)-[RTF]\d+", m)
            and (m.split("-")[0] in expected_prefixes)
        ]
        if drifted:
            issues.append(
                CheckIssue(
                    code="DRAFT_MODEL_DRIFT",
                    severity="high",
                    category="needs_review",
                    message=(
                        f"响应草稿中出现与企业事实不符的型号字符【{', '.join(drifted)}】"
                        f"（企业事实记录型号为【{', '.join(sorted(expected_models))}】），疑似模型改写失真。"
                    ),
                    suggested_action="核对并修正为企业事实中的准确型号后再确认",
                )
            )

    # 4b. A model draft for an uploaded tender names only the bid model; another model's figures are not this bid's.
    bid_model = (state.product_model or "").strip()
    if req.origin == "uploaded_pdf" and bid_model and not row.user_edited and row.model_draft:
        others = sorted(
            m for m in model_tokens(row.model_draft, ignore=req.raw_text) if _norm_model(m) != _norm_model(bid_model)
        )
        if others:
            issues.append(
                CheckIssue(
                    code="DRAFT_NAMES_OTHER_MODEL",
                    severity="high",
                    category="needs_review",
                    message=f"响应草稿提到非所投型号【{'、'.join(others)}】（本项目所投型号【{bid_model}】），不能直接作为投标响应。",
                    suggested_action=f"删去或改写为所投型号 {bid_model} 的参数与证明后再确认",
                )
            )

    # 5. Any confirmed response or evidence change invalidates the old confirmation.
    response_changed = bool(
        row.confirmed_at
        and (
            not row.confirmed_response_hash
            or row.confirmed_response_hash != compute_response_hash(row)
        )
    )
    if (evidence_changed or response_changed) and row.confirmed_at:
        row.needs_recheck = True
        if evidence_changed and response_changed:
            row.recheck_reason = "响应内容及其关联企业资料均已变化，旧版人工确认自动失效，需重新复核确认。"
        elif response_changed:
            row.recheck_reason = "响应内容已变化，旧版人工确认自动失效，需重新复核确认。"
        else:
            row.recheck_reason = "关联企业资料已更新，旧版人工确认自动失效，需重新复核确认。"
        row.confirmed_by = None
        row.confirmed_at = None
        row.confirmed_evidence_hash = None
        row.confirmed_response_hash = None
        issues.append(
            CheckIssue(
                code="STALE_CONFIRMATION",
                severity="high",
                category="stale_confirmation",
                message=row.recheck_reason,
                suggested_action="核对当前响应与全部依据后重新点击确认",
            )
        )

    # 6. Final status & default deviation (never auto-set 无偏差 unless supported or confirmed!)
    row.issues = issues

    if row.confirmed_at and not row.needs_recheck and not any(i.severity == "high" for i in issues):
        row.status = RowStatus.CONFIRMED
    elif has_mismatch:
        row.status = RowStatus.MISMATCH
        if not row.user_edited:
            row.deviation = "待补充"
            row.deviation_note = NOTE_MISMATCH_PENDING
    elif has_missing_material:
        row.status = RowStatus.MISSING_MATERIAL
        if not row.user_edited:
            row.deviation = "待补充"
            row.deviation_note = NOTE_MISSING_PENDING
    elif (
        has_ambiguous
        or req.source_status != SourceStatus.BOUND
        or row.needs_recheck
        or any(i.category in {"copy_paste", "ocr_warning", "stale_confirmation", "needs_review"} for i in issues)
    ):
        row.status = RowStatus.NEEDS_REVIEW
        if not row.user_edited:
            row.deviation = "待补充"
            row.deviation_note = NOTE_REVIEW_PENDING
    else:
        row.status = RowStatus.SUPPORTED
        if not row.user_edited:
            # Ready for human confirmation; keep explicit prompt that human must confirm!
            row.deviation = default_deviation_label(state.template_id, "none")
            row.deviation_note = f"依据：{row.evidence_note}{_PENDING_SUFFIX}"

    return row
