# Exam Protocol v1.0 速查手册

本手册与 `schema/exam.schema.json` 及 `plugin/validator.py` 保持一致。调用 `create_exam` 时，插件会自动补全默认 `schemaVersion`、`createdAt`、`gradingPolicy`、`errorCauseOptions` 与 `examRules`，并对所有必填项和语义关系做严格校验。

## 1. 顶层结构

```json
{
  "schemaVersion": "1.0",
  "examId": "math-func-20261214-01",
  "title": "试卷主标题",
  "subtitle": "副标题 / 题量与满分说明",
  "subject": "math",
  "timeLimitSec": 900,
  "examRules": ["卷首提示（可选，插件会自动补默认提示）"],
  "gradingPolicy": {
    "revealMode": "after_submit",
    "partialCreditMultiChoice": true,
    "blankDefaultNormalize": {
      "trim": true,
      "caseInsensitive": true,
      "collapseSpaces": true,
      "fullWidthToHalfWidth": true
    }
  },
  "errorCauseOptions": ["概念混淆", "审题不清", "计算失误", "时间不够"],
  "materials": [],
  "sections": []
}
```

- `examId`：仅允许字母、数字、`.`、`_`、`-`，不能含 `..`（省略时插件会自动生成唯一 ID）。
- `gradingPolicy.revealMode`：固定为 `"after_submit"`。

## 2. 五种题型精确格式

### 2.1 单选 (`single_choice`) / 判断 (`true_false`)
```json
{
  "id": "q1",
  "number": 1,
  "type": "single_choice",
  "score": 2,
  "materialId": null,
  "stem": "题干文本",
  "options": [
    { "key": "A", "text": "选项 A" },
    { "key": "B", "text": "选项 B" },
    { "key": "C", "text": "选项 C" },
    { "key": "D", "text": "选项 D" }
  ],
  "answer": { "value": "B", "autoGradable": true },
  "analysis": {
    "summary": "一句话结论",
    "detail": "完整步骤解析",
    "distractors": { "A": "干扰项 A 为什么错", "C": "...", "D": "..." },
    "knowledgeTags": ["知识点1"],
    "evidence": []
  }
}
```
- `true_false` 的 `options` 可省略（插件默认补 `T` / `F`），`answer.value` 填 `"T"` 或 `"F"`。

### 2.2 多选 (`multiple_choice`)
- 与单选相同，但 `answer` 使用 `"values": ["A", "C"]`（所有键必须存在于 `options` 中）。漏选且无错选默认得一半分。

### 2.3 填空 (`fill_blank`)
```json
{
  "id": "q2",
  "number": 2,
  "type": "fill_blank",
  "score": 4,
  "materialId": null,
  "stem": "斜边 AB = {{blank:0}}，斜边上的高 CD = {{blank:1}}。",
  "blanks": [
    {
      "index": 0,
      "label": "斜边 AB",
      "placeholder": "如 10",
      "inputMode": "decimal",
      "accept": ["10", "10.0"],
      "numericTolerance": 0.001
    },
    {
      "index": 1,
      "label": "高 CD",
      "placeholder": "如 4.8 或 24/5",
      "inputMode": "text",
      "accept": ["4.8", "4.80", "24/5"],
      "numericTolerance": 0.001
    }
  ],
  "allowHandwritingDraft": true,
  "answer": {
    "blanks": [["10"], ["4.8", "24/5"]],
    "autoGradable": true
  },
  "analysis": {
    "summary": "勾股定理加等面积法。",
    "detail": "AB = √(6² + 8²) = 10；CD = (6 × 8) / 10 = 4.8。",
    "knowledgeTags": ["勾股定理", "等面积法"]
  }
}
```
- `stem` 中的 `{{blank:0}}`、`{{blank:1}}` 索引必须与 `blanks[].index` 完全一致。

### 2.4 简答 / 推导 (`short_answer`)
```json
{
  "id": "q3",
  "number": 3,
  "type": "short_answer",
  "score": 5,
  "materialId": null,
  "stem": "推导题题干（支持文字输入或在下方手写推导留稿）。",
  "allowHandwritingDraft": true,
  "answer": {
    "autoGradable": false,
    "referenceText": "完整参考解答",
    "rubricPoints": [
      { "id": "r1", "text": "采分点 1", "points": 2 },
      { "id": "r2", "text": "采分点 2", "points": 3 }
    ]
  },
  "analysis": {
    "summary": "核心思路总结",
    "detail": "易错点与扩展说明",
    "knowledgeTags": ["推导证明"]
  }
}
```
- `answer.autoGradable` 必须为 `false`。`rubricPoints` 各分值之和应等于 `score`。

## 3. 阅读与听力材料 (`materials[]`) 及原文定位 (`evidence[]`)

```json
{
  "id": "mat-reading-1",
  "kind": "reading",
  "title": "Reading Passage · Title",
  "instructions": "共 3 题，可在题面开启防误触圈画。",
  "hideTextUntilSubmit": false,
  "blocks": [
    {
      "blockId": "p1",
      "label": "Paragraph 1",
      "sentences": [
        { "anchorId": "mat-reading-1-p1-s1", "text": "First sentence." },
        { "anchorId": "mat-reading-1-p1-s2", "text": "Second sentence." }
      ]
    }
  ]
}
```

关联题目的 `materialId` 填 `"mat-reading-1"`，解析 `evidence` 填：
```json
{
  "materialId": "mat-reading-1",
  "anchorIds": ["mat-reading-1-p1-s2"],
  "quote": "Second sentence.",
  "timeRangeSec": [6.5, 14.2],
  "note": "直接对应题干问法"
}
```
- `timeRangeSec` 仅听力题需要，取自 `generate_listening_audio` 返回的句子 `startSec` 和 `endSec`。
- 听力材料不要手写瞎猜时间戳：先调用 `generate_listening_audio`，把返回的 `material` 对象直接放进 `materials[]`。

## 4. 矢量 SVG 配图白名单 (`figure.svg`)

- 允许标签：`svg`, `g`, `path`, `line`, `polyline`, `polygon`, `rect`, `circle`, `ellipse`, `text`, `tspan`
- 允许属性：`viewBox`, `width`, `height`, `x`, `y`, `x1`, `y1`, `x2`, `y2`, `cx`, `cy`, `r`, `rx`, `ry`, `d`, `points`, `fill`, `stroke`, `stroke-width`, `stroke-dasharray`, `stroke-linecap`, `stroke-linejoin`, `font-size`, `font-weight`, `text-anchor`, `opacity`, `transform`, `xmlns`
- 禁止 `script`、`foreignObject`、`image`、`on*` 事件和 `javascript:`/`url()`。
- 主线条和标注文字建议用 `stroke="currentColor"`、`fill="currentColor"`，重点辅助线可用 `#1F5FA8` 或 `#D9534F`，在浅色考卷与深色护眼模式下都清晰可读。
