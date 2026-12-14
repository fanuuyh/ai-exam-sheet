#!/usr/bin/env python3
"""
Exam Protocol v1.0 Normalizer & Validator (Zero-required-dependency, enhanced with jsonschema if installed).

Checks both structural JSON Schema compliance and deep semantic invariants:
- Unique IDs across materials, anchors, sections, and questions
- Valid answer keys matching declared options
- Inline {{blank:i}} placeholders matching blanks[] definitions
- Material & evidence anchor references resolving cleanly
- Safe pure-SVG whitelist matching web/answer-sheet.html
- Strict deferred grading (revealMode == "after_submit")
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import secrets
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
BLANK_PLACEHOLDER_RE = re.compile(r"\{\{blank:(\d+)\}\}")
DANGEROUS_VAL_RE = re.compile(r"javascript:|data:|url\s*\(", re.IGNORECASE)

ALLOWED_SVG_TAGS = {
    "svg", "g", "path", "line", "polyline", "polygon",
    "rect", "circle", "ellipse", "text", "tspan",
}

ALLOWED_SVG_ATTRS = {
    "viewBox", "width", "height", "x", "y", "x1", "y1", "x2", "y2",
    "cx", "cy", "r", "rx", "ry", "d", "points", "fill", "stroke",
    "stroke-width", "stroke-dasharray", "stroke-linecap", "stroke-linejoin",
    "font-size", "font-weight", "text-anchor", "opacity", "transform", "xmlns",
}

DEFAULT_ERROR_CAUSES = [
    "概念混淆",
    "审题不清",
    "计算失误",
    "思路卡壳",
    "记忆模糊",
    "时间不够",
]

DEFAULT_GRADING_POLICY = {
    "revealMode": "after_submit",
    "partialCreditMultiChoice": True,
    "blankDefaultNormalize": {
        "trim": True,
        "caseInsensitive": True,
        "collapseSpaces": True,
        "fullWidthToHalfWidth": True,
    },
}


def slugify_exam_id(raw: str | None, subject: str = "exam") -> str:
    if raw:
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw.strip()).strip("-.")
        if cleaned and ".." not in cleaned and SAFE_ID_RE.match(cleaned):
            return cleaned[:80]
    subj = re.sub(r"[^a-zA-Z0-9]+", "-", (subject or "exam").lower()).strip("-") or "exam"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    suffix = secrets.token_hex(2)
    return f"{subj}-{stamp}-{suffix}"


def normalize_exam(raw_exam: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized deep copy with safe v1.0 defaults filled in."""
    exam = copy.deepcopy(raw_exam)

    exam.setdefault("schemaVersion", "1.0")
    subject = str(exam.get("subject") or "general").strip() or "general"
    exam["subject"] = subject
    if not exam.get("examId") or not SAFE_ID_RE.match(str(exam.get("examId", ""))):
        exam["examId"] = slugify_exam_id(str(exam.get("examId") or ""), subject=subject)
    exam.setdefault("createdAt", dt.datetime.now().astimezone().isoformat(timespec="seconds"))

    gp = exam.get("gradingPolicy")
    if not isinstance(gp, dict):
        exam["gradingPolicy"] = copy.deepcopy(DEFAULT_GRADING_POLICY)
    else:
        gp.setdefault("revealMode", "after_submit")
        gp.setdefault("partialCreditMultiChoice", True)
        bn = gp.get("blankDefaultNormalize")
        if not isinstance(bn, dict):
            gp["blankDefaultNormalize"] = copy.deepcopy(DEFAULT_GRADING_POLICY["blankDefaultNormalize"])
        else:
            for k, v in DEFAULT_GRADING_POLICY["blankDefaultNormalize"].items():
                bn.setdefault(k, v)

    if not exam.get("errorCauseOptions"):
        exam["errorCauseOptions"] = list(DEFAULT_ERROR_CAUSES)

    if not exam.get("examRules"):
        exam["examRules"] = [
            "作答期只记录选择、填空、标疑与手写笔迹，不提示对错也不泄露解析。",
            "全部作答完成后点击「交卷判分」统一算分、标红绿并展开解析与原文定位。",
            "交卷后点击「回传 Agent → 一键直传本地服务」，即可让 AI 读取错题与手写草稿进行讲评。",
        ]

    # Normalize materials
    for mat in exam.get("materials") or []:
        if not isinstance(mat, dict):
            continue
        if mat.get("kind") == "listening" and "hideTextUntilSubmit" not in mat:
            mat["hideTextUntilSubmit"] = True

    # Normalize sections & questions
    q_running_num = 1
    for s_idx, sec in enumerate(exam.get("sections") or [], start=1):
        if not isinstance(sec, dict):
            continue
        sec.setdefault("id", f"sec-{s_idx}")
        default_score = sec.get("defaultScore")
        for q in sec.get("questions") or []:
            if not isinstance(q, dict):
                continue
            if "id" not in q or not q["id"]:
                q["id"] = f"q{q_running_num}"
            if "number" not in q or q["number"] is None:
                q["number"] = q_running_num
            q_running_num += 1

            qtype = q.get("type")
            if "score" not in q and isinstance(default_score, (int, float)):
                q["score"] = default_score

            # True/False default options
            if qtype == "true_false" and not q.get("options"):
                q["options"] = [
                    {"key": "T", "text": "正确（True）"},
                    {"key": "F", "text": "错误（False）"},
                ]

            ans = q.get("answer")
            if not isinstance(ans, dict):
                ans = {}
                q["answer"] = ans

            if qtype in ("single_choice", "multiple_choice", "true_false"):
                ans.setdefault("autoGradable", True)
            elif qtype == "fill_blank":
                ans.setdefault("autoGradable", True)
                blanks = q.get("blanks")
                if isinstance(blanks, list) and blanks:
                    for b_i, b in enumerate(blanks):
                        if isinstance(b, dict) and "index" not in b:
                            b["index"] = b_i
                    if "blanks" not in ans:
                        ordered = sorted(
                            [b for b in blanks if isinstance(b, dict)],
                            key=lambda x: x.get("index", 0),
                        )
                        ans["blanks"] = [list(b.get("accept") or []) for b in ordered]
                elif isinstance(ans.get("blanks"), list) and not blanks:
                    q["blanks"] = [
                        {"index": idx, "accept": list(acc) if isinstance(acc, list) else [str(acc)]}
                        for idx, acc in enumerate(ans["blanks"])
                    ]
            elif qtype == "short_answer":
                ans["autoGradable"] = False
                q.setdefault("allowHandwritingDraft", True)

    return exam


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _validate_svg(svg_markup: str, loc: str, errors: list[str], warnings: list[str]) -> None:
    if not isinstance(svg_markup, str) or not svg_markup.strip():
        errors.append(f"{loc}: figure.svg 不能为空字符串")
        return
    try:
        root = ET.fromstring(svg_markup)
    except ET.ParseError as exc:
        errors.append(f"{loc}: figure.svg XML 解析失败: {exc}")
        return

    if _strip_ns(root.tag).lower() != "svg":
        errors.append(f"{loc}: figure.svg 根节点必须是 <svg>")
        return

    if "viewBox" not in root.attrib:
        warnings.append(f"{loc}: figure.svg 建议设置 viewBox 以确保高分屏与平板自适应缩放")

    for elem in root.iter():
        tag = _strip_ns(elem.tag).lower()
        if tag not in ALLOWED_SVG_TAGS:
            errors.append(f"{loc}: figure.svg 包含白名单外标签 <{tag}>")
        for attr_name, attr_val in elem.attrib.items():
            clean_attr = _strip_ns(attr_name)
            if clean_attr.lower().startswith("on"):
                errors.append(f"{loc}: figure.svg 禁止事件属性 {clean_attr}")
            elif clean_attr not in ALLOWED_SVG_ATTRS:
                warnings.append(f"{loc}: figure.svg 属性 {clean_attr} 不在渲染白名单内，前端会自动忽略")
            if DANGEROUS_VAL_RE.search(attr_val or ""):
                errors.append(f"{loc}: figure.svg 属性 {clean_attr} 包含禁止协议或 url()")


def validate_exam(
    exam: dict[str, Any],
    schema_path: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Validate exam dict. Returns (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(exam, dict):
        return ["顶层试卷必须是 JSON 对象"], warnings

    # 1. JSON Schema validation if jsonschema is installed
    if schema_path and schema_path.is_file():
        try:
            import jsonschema  # type: ignore

            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            validator = jsonschema.Draft202012Validator(schema)
            for err in sorted(validator.iter_errors(exam), key=lambda e: list(e.path)):
                path_str = ".".join(str(p) for p in err.path) or "(root)"
                errors.append(f"Schema [{path_str}]: {err.message}")
        except ImportError:
            pass
        except Exception as exc:
            warnings.append(f"跳过 jsonschema 校验（{exc}），已改用内置校验")

    # 2. Built-in structural + deep semantic checks
    if exam.get("schemaVersion") != "1.0":
        errors.append("schemaVersion 必须为 \"1.0\"")

    eid = exam.get("examId")
    if not isinstance(eid, str) or not SAFE_ID_RE.match(eid) or ".." in eid:
        errors.append("examId 必须为非空字符串且仅包含字母、数字、._-，不能含 ..")

    if not isinstance(exam.get("title"), str) or not exam["title"].strip():
        errors.append("title 不能为空")

    gp = exam.get("gradingPolicy")
    if isinstance(gp, dict) and gp.get("revealMode") not in (None, "after_submit"):
        errors.append("gradingPolicy.revealMode 必须为 \"after_submit\"（作答期只记录不判对错）")

    # Materials & anchors index
    materials_index: dict[str, set[str]] = {}
    for m_idx, mat in enumerate(exam.get("materials") or []):
        loc = f"materials[{m_idx}]"
        if not isinstance(mat, dict):
            errors.append(f"{loc}: 必须是对象")
            continue
        mid = mat.get("id")
        if not isinstance(mid, str) or not mid.strip():
            errors.append(f"{loc}: 缺少 id")
            continue
        if mid in materials_index:
            errors.append(f"{loc}: 重复的 material.id = {mid}")
        anchors: set[str] = set()
        materials_index[mid] = anchors

        if mat.get("kind") == "listening":
            if not mat.get("audio") or not isinstance(mat["audio"], dict) or not mat["audio"].get("src"):
                warnings.append(f"{loc}({mid}): 听力材料未配置 audio.src，可先调用 generate_listening_audio 生成")
            if mat.get("hideTextUntilSubmit") is False:
                warnings.append(f"{loc}({mid}): 听力材料 hideTextUntilSubmit=false 会在作答期展示原文")

        for b_idx, blk in enumerate(mat.get("blocks") or []):
            if not isinstance(blk, dict):
                continue
            for s_idx, sent in enumerate(blk.get("sentences") or []):
                if not isinstance(sent, dict):
                    continue
                aid = sent.get("anchorId")
                if not isinstance(aid, str) or not aid.strip():
                    errors.append(f"{loc}.blocks[{b_idx}].sentences[{s_idx}]: 缺少 anchorId")
                elif aid in anchors:
                    errors.append(f"{loc}({mid}): 重复的 anchorId = {aid}")
                else:
                    anchors.add(aid)

        for f_idx, fig in enumerate(mat.get("figures") or []):
            if isinstance(fig, dict) and fig.get("svg"):
                _validate_svg(fig["svg"], f"{loc}.figures[{f_idx}]", errors, warnings)

    sections = exam.get("sections")
    if not isinstance(sections, list) or len(sections) == 0:
        errors.append("sections 必须为非空数组")
        return errors, warnings

    seen_sec_ids: set[str] = set()
    seen_q_ids: set[str] = set()
    total_questions = 0

    for s_idx, sec in enumerate(sections):
        sloc = f"sections[{s_idx}]"
        if not isinstance(sec, dict):
            errors.append(f"{sloc}: 必须是对象")
            continue
        sid = sec.get("id")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(f"{sloc}: 缺少 id")
        elif sid in seen_sec_ids:
            errors.append(f"{sloc}: 重复的 section.id = {sid}")
        else:
            seen_sec_ids.add(sid)

        qs = sec.get("questions")
        if not isinstance(qs, list) or len(qs) == 0:
            errors.append(f"{sloc}({sid}): questions 不能为空")
            continue

        for q_idx, q in enumerate(qs):
            total_questions += 1
            qloc = f"{sloc}.questions[{q_idx}]"
            if not isinstance(q, dict):
                errors.append(f"{qloc}: 必须是对象")
                continue

            qid = q.get("id")
            if not isinstance(qid, str) or not qid.strip():
                errors.append(f"{qloc}: 缺少 id")
            elif qid in seen_q_ids:
                errors.append(f"{qloc}: 重复的 question.id = {qid}")
            else:
                seen_q_ids.add(qid)
                qloc = f"question({qid})"

            qtype = q.get("type")
            if qtype not in ("single_choice", "multiple_choice", "true_false", "fill_blank", "short_answer"):
                errors.append(f"{qloc}: 无效题型 type={qtype}")
                continue

            score = q.get("score")
            if not isinstance(score, (int, float)) or score < 0:
                errors.append(f"{qloc}: score 必须为非负数字")

            stem = q.get("stem")
            if not isinstance(stem, str) or not stem.strip():
                errors.append(f"{qloc}: stem 不能为空")
                stem = ""

            mat_id = q.get("materialId")
            if mat_id is not None and mat_id not in materials_index:
                errors.append(f"{qloc}: materialId='{mat_id}' 未在 materials[] 中定义")

            fig = q.get("figure")
            if isinstance(fig, dict) and fig.get("svg"):
                _validate_svg(fig["svg"], f"{qloc}.figure", errors, warnings)

            ans = q.get("answer")
            if not isinstance(ans, dict):
                errors.append(f"{qloc}: 缺少 answer 对象")
                continue

            # Type-specific semantic validation
            if qtype in ("single_choice", "true_false"):
                opts = q.get("options")
                if not isinstance(opts, list) or len(opts) < 2:
                    errors.append(f"{qloc}: {qtype} 至少需要 2 个选项")
                else:
                    opt_keys = [o.get("key") for o in opts if isinstance(o, dict)]
                    if len(set(opt_keys)) != len(opt_keys):
                        errors.append(f"{qloc}: options 中存在重复的 key")
                    val = ans.get("value")
                    if not isinstance(val, str) or val not in opt_keys:
                        errors.append(f"{qloc}: answer.value='{val}' 不在选项键 {opt_keys} 中")

            elif qtype == "multiple_choice":
                opts = q.get("options")
                if not isinstance(opts, list) or len(opts) < 2:
                    errors.append(f"{qloc}: multiple_choice 至少需要 2 个选项")
                else:
                    opt_keys = [o.get("key") for o in opts if isinstance(o, dict)]
                    if len(set(opt_keys)) != len(opt_keys):
                        errors.append(f"{qloc}: options 中存在重复的 key")
                    vals = ans.get("values")
                    if not isinstance(vals, list) or len(vals) == 0:
                        errors.append(f"{qloc}: multiple_choice 需要非空数组 answer.values")
                    else:
                        bad = [v for v in vals if v not in opt_keys]
                        if bad:
                            errors.append(f"{qloc}: answer.values 中包含不存在的选项键 {bad}")

            elif qtype == "fill_blank":
                blanks = q.get("blanks")
                if not isinstance(blanks, list) or len(blanks) == 0:
                    errors.append(f"{qloc}: fill_blank 必须提供非空 blanks[]")
                else:
                    indices = []
                    for b_i, b in enumerate(blanks):
                        if not isinstance(b, dict):
                            errors.append(f"{qloc}.blanks[{b_i}]: 必须是对象")
                            continue
                        idx_val = b.get("index")
                        indices.append(idx_val)
                        acc = b.get("accept")
                        if not isinstance(acc, list) or len(acc) == 0:
                            errors.append(f"{qloc}.blanks[{b_i}]: accept 必须是非空数组")
                    expected_indices = list(range(len(blanks)))
                    if sorted(i for i in indices if isinstance(i, int)) != expected_indices:
                        errors.append(f"{qloc}: blanks[].index 必须从 0 连续递增（期望 {expected_indices}，实际 {indices}）")

                    placeholders = {int(m) for m in BLANK_PLACEHOLDER_RE.findall(stem)}
                    if placeholders and placeholders != set(expected_indices):
                        errors.append(
                            f"{qloc}: stem 中的 {{{{blank:i}}}} 占位索引 {sorted(placeholders)} 与 blanks[] 索引 {expected_indices} 不一致"
                        )
                    elif not placeholders:
                        warnings.append(f"{qloc}: stem 中未包含 {{{{blank:0}}}} 行内占位符，前端将在题干下方独立展示填空框")

            elif qtype == "short_answer":
                if ans.get("autoGradable") is not False:
                    errors.append(f"{qloc}: short_answer 的 answer.autoGradable 必须为 false")
                if not ans.get("referenceText") and not ans.get("rubricPoints"):
                    warnings.append(f"{qloc}: 建议为简答题提供 referenceText 或 rubricPoints，方便交卷后自评与讲评")
                rubric = ans.get("rubricPoints")
                if isinstance(rubric, list) and rubric and isinstance(score, (int, float)):
                    r_sum = sum(float(r.get("points", 0)) for r in rubric if isinstance(r, dict))
                    if abs(r_sum - float(score)) > 0.01:
                        warnings.append(f"{qloc}: rubricPoints 分值之和（{r_sum}）与题目满分（{score}）不一致")

            # Analysis & evidence check
            analysis = q.get("analysis")
            if not isinstance(analysis, dict) or (not analysis.get("summary") and not analysis.get("detail")):
                warnings.append(f"{qloc}: 建议补充 analysis.summary / detail，避免交卷后解析为空")
            elif isinstance(analysis.get("evidence"), list):
                for ev_i, ev in enumerate(analysis["evidence"]):
                    if not isinstance(ev, dict):
                        continue
                    ev_mid = ev.get("materialId")
                    if ev_mid not in materials_index:
                        errors.append(f"{qloc}.analysis.evidence[{ev_i}]: materialId='{ev_mid}' 未定义")
                    else:
                        valid_anchors = materials_index[ev_mid]
                        for aid in ev.get("anchorIds") or []:
                            if aid not in valid_anchors:
                                errors.append(
                                    f"{qloc}.analysis.evidence[{ev_i}]: anchorId='{aid}' 在材料 '{ev_mid}' 中不存在"
                                )

    if total_questions == 0:
        errors.append("试卷至少需要包含 1 道题目")

    return errors, warnings


def summarize_exam_stats(exam: dict[str, Any]) -> dict[str, Any]:
    q_count = 0
    max_score = 0.0
    type_counts: dict[str, int] = {}
    for sec in exam.get("sections") or []:
        for q in sec.get("questions") or []:
            q_count += 1
            max_score += float(q.get("score", 0))
            qt = str(q.get("type", "unknown"))
            type_counts[qt] = type_counts.get(qt, 0) + 1
    return {
        "examId": exam.get("examId"),
        "title": exam.get("title"),
        "subject": exam.get("subject", "general"),
        "sectionCount": len(exam.get("sections") or []),
        "questionCount": q_count,
        "maxScore": round(max_score, 2),
        "typeCounts": type_counts,
        "materialCount": len(exam.get("materials") or []),
    }
