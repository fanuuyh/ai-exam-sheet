#!/usr/bin/env python3
"""
CLI companion for Exam Sheet Plugin.

Enables Skill-only / non-MCP AI hosts (or manual terminal usage) to invoke the exact
same validation, exam creation, server auto-start, listening synthesis, and submission
reading logic as the MCP plugin.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from exam_mcp_server import (
    DEFAULT_PORT,
    tool_create_exam,
    tool_delete_exam,
    tool_ensure_server,
    tool_generate_listening_audio,
    tool_get_exam_protocol,
    tool_get_submission,
    tool_list_exams,
    tool_list_submissions,
)


def _print_json(data: object) -> None:
    sys.stdout.buffer.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenBot Exam Sheet CLI（可独立于 MCP 运行）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_srv = sub.add_parser("ensure-server", help="确保本地答题卡服务运行并输出地址")
    p_srv.add_argument("--port", type=int, default=DEFAULT_PORT)

    p_proto = sub.add_parser("protocol", help="输出试卷协议速查与最小模板")
    p_proto.add_argument("--full-schema", action="store_true")

    p_create = sub.add_parser("create", help="校验并导入试卷 JSON，返回直达链接")
    p_create.add_argument("file", help="试卷 JSON 文件路径（或 - 从 stdin 读取）")
    p_create.add_argument("--no-overwrite", action="store_true")
    p_create.add_argument("--port", type=int, default=DEFAULT_PORT)

    p_list = sub.add_parser("list", help="列出题库中所有试卷与链接")
    p_list.add_argument("--port", type=int, default=DEFAULT_PORT)

    p_del = sub.add_parser("delete", help="按 examId 删除试卷")
    p_del.add_argument("exam_id")
    p_del.add_argument("--allow-sample", action="store_true")

    p_audio = sub.add_parser("audio", help="根据脚本 JSON 合成带时间戳的听力音频")
    p_audio.add_argument("script_file", help="包含 examId/materialId/title/blocks 的 JSON 文件")

    p_sub = sub.add_parser("submission", help="读取最新或指定交卷摘要")
    p_sub.add_argument("--exam-id", default=None)
    p_sub.add_argument("--filename", default=None)

    p_subs = sub.add_parser("submissions", help="列出历史交卷记录")
    p_subs.add_argument("--limit", type=int, default=20)

    args = parser.parse_args()

    try:
        if args.cmd == "ensure-server":
            res = tool_ensure_server({"port": args.port})
        elif args.cmd == "protocol":
            res = tool_get_exam_protocol({"includeFullSchema": args.full_schema})
        elif args.cmd == "create":
            raw = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
            res = tool_create_exam({"exam": raw, "overwrite": not args.no_overwrite, "port": args.port})
        elif args.cmd == "list":
            res = tool_list_exams({"port": args.port})
        elif args.cmd == "delete":
            res = tool_delete_exam({"examId": args.exam_id, "allowSample": args.allow_sample})
        elif args.cmd == "audio":
            payload = json.loads(Path(args.script_file).read_text(encoding="utf-8"))
            res = tool_generate_listening_audio(payload)
        elif args.cmd == "submission":
            res = tool_get_submission({"examId": args.exam_id, "filename": args.filename})
        elif args.cmd == "submissions":
            res = tool_list_submissions({"limit": args.limit})
        else:
            raise ValueError(f"Unknown command: {args.cmd}")

        _print_json(res)
        return 0 if res.get("ok", True) else 1
    except Exception as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
