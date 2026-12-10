"""Proof documents a tender clause asks the bidder to attach, and whether company material supplies them.

Real invalid-bid reasons (research/invalid_bid_reasons) are dominated by "未提供检测报告/证书/承诺函/佐证材料"
and "证明材料型号与投标型号不一致/无型号". Clauses on uploaded tenders carry these as ``required_materials``
keys from ``PROOF_KINDS``; ``rules.evaluate_row`` refuses to treat such a row as supported until the matched
company facts actually mention the proof, and checks the model printed on it.
"""

from __future__ import annotations

import re

from .models import CompanyFact

# key -> (中文名, pattern for the proof itself). Text is NFKC-normalized, so "（" arrives as "(".
PROOF_KINDS: dict[str, tuple[str, str]] = {
    "test_report": ("检测/检验报告", r"检测报告|检验报告|检验\(测\)报告|测试报告|试验报告|试验证书|型式试验"),
    "certificate": ("证书/许可证", r"证书|许可证"),
    "commitment": ("承诺函", r"承诺函|承诺书|承诺"),
    "screenshot": ("截图", r"截图"),
    "authorization": ("授权书", r"授权书|授权函"),
    "proof": ("佐证材料", r"佐证材料|证明材料|证明文件"),
}
PROOF_LABELS_ZH = {k: v[0] for k, v in PROOF_KINDS.items()}

# A clause asks for the proof only when a verb of supplying it comes first ("须提供…检测报告",
# "具备…认证证书"). The ask may run past a comma ("提供售后服务方案,包含《售后服务承诺书》"), but not into
# a segment about someone else: "提供设备安装调试，检测报告由采购人自行委托" does not ask the bidder for it.
_ASK = r"(?:提供|附上|附有|附|出具|提交|具有|具备|取得|持有)"
# "无需/不需要/可不/免于 提供…" waives the proof.
_NOT_ASKED = re.compile(r"(?:无需|无须|毋需|毋须|不需要?|不必|不要求|不用|可不|可以不|免于?)$")
# A bare "不提供" waives it too, unless the clause goes on to say what happens if it is missing
# ("不提供检测报告的，按无效投标处理").
_BARE_NOT = re.compile(r"不$")
_OTHER_PARTY = re.compile(r"由|采购人|采购方|招标人|甲方|业主|自行")
_CONSEQUENCE = re.compile(r"的[，,]?[^。；;]{0,12}(?:无效|废标|否决|不予|不得|不通过|扣)")
# What a clause must name to ask for the proof. A bare "承诺" followed by what is promised is a service
# promise ("并承诺2小时到场"); only the letter itself, or "提供…承诺" ending the phrase ("提供绿色施工承诺。"),
# asks for a document.
_ASK_PATS = {k: pat for k, (_, pat) in PROOF_KINDS.items()}
_ASK_PATS["commitment"] = r"承诺函|承诺书|书面承诺"
_ASK_RES = {
    k: re.compile(
        _ASK
        + r"[^。；;!?！？]{0,40}?(?:"
        + pat
        + ")|(?:"
        + pat
        + r")[^。；;!?！？]{0,8}?(?<![无不])(?:须|需|应|必须)要?"
        + _ASK
        + ("|" + _ASK + r"[^。；;!?！？，,]{0,40}?承诺(?=$|[，,。；;、:：()\s]|及|和|并|且|原件|原$|复印件|扫描件|文件)" if k == "commitment" else "")
    )
    for k, pat in _ASK_PATS.items()
}

# Company text naming the proof, unless it says the proof is absent or still to come ("未提供检测报告").
_HAVE_RES = {k: re.compile(pat) for k, (_, pat) in PROOF_KINDS.items()}
# "未经涂改的检测报告" / "未过期的证书" are present, not absent.
_ABSENT = re.compile(r"(?:未(?!经|过期|超|失效)|缺少|缺失|待补|暂无|尚无|没有|并无|无法|不能)[^，。；;,]{0,6}$")
# ...or after it: "检测报告暂未提供" / "检测报告待补" / "检测报告缺失".
_ABSENT_AFTER = re.compile(r"^[^，。；;,]{0,3}?(?:(?:暂|尚|仍|还)?(?:未|待)(?:提供|附|上传|出具|补|取得)|缺失|暂缺|后补)")
# Any concrete proof also serves a generic "佐证材料" demand.
_ANY_PROOF = re.compile(
    r"报告|证书|许可证|证明|截图|彩页|说明书|白皮书|承诺函|授权书|附件|合同|发票|中标通知书|见第\s*\d+\s*页"
)


def required_proofs(clause_text: str) -> list[str]:
    """Proof kinds a tender clause asks for, in PROOF_KINDS order."""
    text = clause_text or ""
    found = []
    for key, ask in _ASK_RES.items():
        for m in ask.finditer(text):
            before = text[max(0, m.start() - 6) : m.start()]
            if _NOT_ASKED.search(before):
                continue
            if _BARE_NOT.search(before) and not _CONSEQUENCE.search(re.split(r"[。；;]", text[m.end() :], 1)[0]):
                continue
            segments = re.split(r"[，,]", m.group(0))
            rest = re.split(r"[，,。；;]", text[m.end() :], 1)[0]
            if len(segments) > 1 and _OTHER_PARTY.search(segments[-1] + rest):
                continue
            # "须提供产品彩页或者产品白皮书或者制造商网页截图等证明材料": the forms are alternatives, so any
            # proof will do, not the last one named.
            found.append("proof" if key != "proof" and "或" in m.group(0) else key)
            break
    return list(dict.fromkeys(found))


def fact_content(f: CompanyFact) -> str:
    """The company's own words for a fact (not the model the parser filled in by default, nor the file name)."""
    return " ".join(str(x or "") for x in (f.raw_excerpt, f.actual_response_spec, f.summary))


def fact_text(f: CompanyFact) -> str:
    """``fact_content`` plus the file name, which may name the proof or the bid model ("XH-YB-V3.2检测报告.pdf")."""
    return f"{f.doc_name or ''} {fact_content(f)}"


def _names(pattern: re.Pattern[str], text: str) -> bool:
    for m in pattern.finditer(text):
        if not _ABSENT.search(text[max(0, m.start() - 10) : m.start()]) and not _ABSENT_AFTER.search(
            text[m.end() : m.end() + 12]
        ):
            return True
    return False


def provides(f: CompanyFact, kind: str) -> bool:
    if kind in f.material_types:
        return True
    text = fact_text(f)
    if kind == "proof":
        return _names(_ANY_PROOF, text) or any(_names(p, text) for p in _HAVE_RES.values())
    return _names(_HAVE_RES[kind], text)


# Model-like identifiers that are really standard, lab or report numbers, or interface/technology names.
_NOT_A_MODEL_PREFIX = {
    "iso", "gb", "gbt", "cnas", "cma", "ccc", "cqc", "iec", "en", "ul", "ce", "yy", "jjg", "jjf", "no", "sn", "hj", "qb",
    "ieee", "astm", "din", "jis", "ga", "jb", "dl", "sj", "gjb",
    "rj", "rs", "usb", "type", "wi", "hdmi", "ddr", "lpddr", "pcie", "sata", "poe", "cat", "nb", "lte", "sfp", "qsfp",
}
_MODEL_RE = re.compile(r"[A-Za-z]{2,8}-[A-Za-z0-9]+(?:-[A-Za-z0-9\.]+)*")
# This tool's own clause ids (UP-R001, HN-T013), which company material cites to target a row.
_REQ_ID_RE = re.compile(r"(?:UP|HN)-[A-Z]\d{3}", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").casefold()


def _model_token_list(text: str, *, ignore: str = "") -> list[str]:
    ignored = _norm(ignore)
    out: list[str] = []
    for tok in (t.rstrip(".") for t in _MODEL_RE.findall(text or "")):
        head = tok.split("-", 1)[0].casefold()
        if (
            head in _NOT_A_MODEL_PREFIX
            or not re.search(r"\d", tok)  # Wi-Fi, Type-C, spec-sheet
            or _REQ_ID_RE.fullmatch(tok)
            or re.search(r"(?:^|-)(?:19|20)\d{2}(?:-|$)", tok)
        ):
            continue
        if _norm(tok) in ignored or tok in out:
            continue
        out.append(tok)
    return out


def model_tokens(text: str, *, ignore: str = "") -> set[str]:
    """Product-model-like tokens in ``text`` (XH-YB-V3.2), minus standard/report numbers, interface names and any
    that already appear in ``ignore`` (the tender clause itself, which may cite a standard or a sample model)."""
    return set(_model_token_list(text, ignore=ignore))


def first_model(text: str) -> str:
    """The first product-model-like token in ``text``, or ""."""
    found = _model_token_list(text)
    return found[0] if found else ""


def mentions_model(text: str, model: str) -> bool:
    return bool(model) and _norm(model) in _norm(text)
