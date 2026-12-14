#!/usr/bin/env python3
"""
Exam Sheet Portable MCP Server (Zero-dependency JSON-RPC 2.0 over stdio).

Exposes 8 tools so any MCP-compatible AI client (OpenBot, Antigravity, Claude Desktop,
Cursor, WorkBuddy, etc.) can:
1. Generate validated v1.0 exams directly from chat and return clickable PC + tablet links
2. Auto-start the local Web Answer Sheet server on demand (no manual bat click required)
3. Synthesize timestamped listening audio automatically (Edge TTS + offline Windows SAPI fallback)
4. Read submitted answers, score breakdowns, weak tags, and handwriting draft PNGs for grading & review

Environment overrides (optional):
- EXAM_SHEET_HOME: project root directory (defaults to parent of plugin/)
- EXAM_SHEET_PORT: local web server port (defaults to 18765)
- EXAM_SHEET_HOST: bind host for local web server (defaults to 0.0.0.0)
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Ensure sibling imports work regardless of current working directory
PLUGIN_DIR = Path(__file__).resolve().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from audio_builder import build_listening_material
from validator import (
    SAFE_ID_RE,
    normalize_exam,
    summarize_exam_stats,
    validate_exam,
)

def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


_load_dotenv(PLUGIN_DIR.parent / ".env")

SUPPORTED_MCP_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
SERVER_NAME = "exam-sheet"
SERVER_VERSION = "1.1.0"

ROOT_DIR = Path(os.environ.get("EXAM_SHEET_HOME") or PLUGIN_DIR.parent).expanduser().resolve()
DEFAULT_PORT = int(os.environ.get("EXAM_SHEET_PORT", "18765"))
DEFAULT_HOST = os.environ.get("EXAM_SHEET_HOST", "0.0.0.0")


def _dirs(root: Path = ROOT_DIR) -> dict[str, Path]:
    paths = {
        "root": root,
        "exams": root / "exams",
        "media": root / "media",
        "schema": root / "schema",
        "state": root / "state",
        "submissions": root / "submissions",
        "drafts": root / "submissions" / "drafts",
        "web": root / "web",
    }
    for p in paths.values():
        p.mkdir(parents=True, exist_ok=True)
    return paths


def _is_tun_fake_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(ip_str)
        # RFC 2544 (198.18.0.0/15) is commonly used by local Clash/Meta TUN interfaces
        return ip in ipaddress.IPv4Network("198.18.0.0/15")
    except ValueError:
        return True


def _ip_sort_key(ip_str: str) -> tuple[int, str]:
    try:
        ip = ipaddress.IPv4Address(ip_str)
        if ip in ipaddress.IPv4Network("100.64.0.0/10"):
            return (2, ip_str)  # Tailscale / CGNAT
        if ip.is_private:
            return (0, ip_str)  # LAN / USB RNDIS
        return (1, ip_str)
    except ValueError:
        return (9, ip_str)


_VIRTUAL_ADAPTER_KEYWORDS = (
    "vmware",
    "vmnet",
    "virtualbox",
    "vbox",
    "vethernet",
    "hyper-v",
    "wsl",
    "meta",
    "clash",
    "mihomo",
    "sing-box",
    "docker",
    "loopback",
    "bluetooth",
    "蓝牙",
)


def _detect_windows_adapter_ips() -> list[str]:
    if os.name != "nt":
        return []
    try:
        proc = subprocess.run(
            ["ipconfig"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = proc.stdout.decode("mbcs", errors="ignore")
    except Exception:
        return []
    ranked: list[tuple[int, str]] = []
    seen: set[str] = set()
    current_header = ""
    for line in raw.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            current_header = line.strip()
            continue
        if "IPv4" not in line and "IP Address" not in line:
            continue
        m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", line)
        if not m:
            continue
        addr = m.group(1)
        if not addr or addr.startswith("127.") or addr.startswith("169.254.") or _is_tun_fake_ip(addr) or addr in seen:
            continue
        hdr_lower = current_header.lower()
        if any(kw in hdr_lower for kw in _VIRTUAL_ADAPTER_KEYWORDS):
            continue
        seen.add(addr)
        if "tailscale" in hdr_lower or ipaddress.IPv4Address(addr) in ipaddress.IPv4Network("100.64.0.0/10"):
            prio = 2
        elif "wireless" in hdr_lower or "wi-fi" in hdr_lower or "wlan" in hdr_lower or "无线" in current_header:
            prio = 0
        else:
            prio = 1
        ranked.append((prio, addr))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [ip for _, ip in ranked]


def detect_reachable_ips() -> list[str]:
    win_ips = _detect_windows_adapter_ips()
    if win_ips:
        return win_ips
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127.") and not _is_tun_fake_ip(primary):
                found.append(primary)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if (
                addr
                and not addr.startswith("127.")
                and not addr.startswith("169.254.")
                and not _is_tun_fake_ip(addr)
                and addr not in found
            ):
                found.append(addr)
    except OSError:
        pass
    return sorted(found, key=_ip_sort_key)


def _check_health(port: int, timeout: float = 1.2) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{port}/api/health"
    try:
        req = urllib.request.Request(url, method="GET")
        # Bypass any system proxy for loopback
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _spawn_windows_wmi_detached(server_script: Path, cwd: Path, host: str, port: int) -> int | None:
    """Spawn server.py via Win32_Process.Create so it survives caller Job Objects & MCP restarts."""
    if os.name != "nt":
        return None
    py_exe = Path(sys.executable)
    pyw = py_exe.with_name("pythonw.exe")
    runner = str(pyw if pyw.is_file() else py_exe)
    cmd_line = f'"{runner}" "{server_script}" --host {host} --port {port} --quiet'
    ps_code = (
        "$startup = New-CimInstance -ClassName Win32_ProcessStartup "
        "-Property @{ ShowWindow = [uint16]0 } -ClientOnly; "
        "$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{ CommandLine = $args[0]; CurrentDirectory = $args[1]; "
        "ProcessStartupInformation = $startup }; "
        "if ($res.ReturnValue -eq 0) { Write-Output $res.ProcessId } else { exit 1 }"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_code, cmd_line, str(cwd)],
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        pid_txt = out.decode("utf-8", errors="ignore").strip()
        return int(pid_txt) if pid_txt.isdigit() else None
    except Exception:
        return None


def ensure_web_server(port: int = DEFAULT_PORT, host: str = DEFAULT_HOST) -> dict[str, Any]:
    """Ensure local server.py is running; launch detached if stopped."""
    dirs = _dirs()
    health = _check_health(port)
    started_now = False
    pid: int | None = None

    if not health:
        server_script = dirs["root"] / "server.py"
        if not server_script.is_file():
            raise FileNotFoundError(f"未找到本地服务脚本: {server_script}")

        # Prefer WMI Win32_Process.Create on Windows so server outlives Job Object / MCP exit
        pid = _spawn_windows_wmi_detached(server_script, dirs["root"], host, port)

        if pid is None:
            log_path = dirs["root"] / "server.log"
            log_fh = open(log_path, "ab")
            try:
                env = dict(os.environ, PYTHONUTF8="1")
                kwargs: dict[str, Any] = {
                    "cwd": str(dirs["root"]),
                    "stdin": subprocess.DEVNULL,
                    "stdout": log_fh,
                    "stderr": subprocess.STDOUT,
                    "close_fds": True,
                    "env": env,
                }
                if os.name == "nt":
                    flags = (
                        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )
                    kwargs["creationflags"] = flags
                else:
                    kwargs["start_new_session"] = True

                proc = subprocess.Popen(
                    [sys.executable, str(server_script), "--host", host, "--port", str(port), "--quiet"],
                    **kwargs,
                )
                pid = proc.pid
            finally:
                log_fh.close()

        # Poll health up to 6 seconds
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            health = _check_health(port, timeout=0.8)
            if health:
                started_now = True
                break
            time.sleep(0.2)

        if not health:
            raise RuntimeError(
                f"已尝试启动本地答题卡服务（端口 {port}），但 6 秒内未通过 /api/health 校验"
            )

    ips = detect_reachable_ips()
    return {
        "ok": True,
        "port": port,
        "alreadyRunning": not started_now,
        "startedNow": started_now,
        "pid": pid,
        "localUrl": f"http://127.0.0.1:{port}/",
        "tabletUrls": [f"http://{ip}:{port}/" for ip in ips],
        "harmonyUsbHint": (
            f"鸿蒙平板连接：USB 共享网络或同局域网打开上方 tabletUrls；"
            f"若开启开发者调试，可执行 hdc rport tcp:{port} tcp:{port} 后直接打开 http://127.0.0.1:{port}/"
        ),
        "projectRoot": str(dirs["root"]),
        "examsDir": str(dirs["exams"]),
        "submissionsDir": str(dirs["submissions"]),
    }


def _build_exam_urls(exam_id: str, port: int = DEFAULT_PORT) -> dict[str, Any]:
    ips = detect_reachable_ips()
    return {
        "localUrl": f"http://127.0.0.1:{port}/?exam={exam_id}",
        "tabletUrls": [f"http://{ip}:{port}/?exam={exam_id}" for ip in ips],
    }


# ---------------------------------------------------------------------------
# Core Tool Implementations
# ---------------------------------------------------------------------------

def tool_ensure_server(args: dict[str, Any]) -> dict[str, Any]:
    port = int(args.get("port") or DEFAULT_PORT)
    return ensure_web_server(port=port)


def tool_get_exam_protocol(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    include_full = bool(args.get("includeFullSchema", False))
    protocol_doc = dirs["root"] / "skills" / "exam-sheet" / "references" / "exam-protocol.md"
    result: dict[str, Any] = {
        "schemaVersion": "1.0",
        "supportedQuestionTypes": [
            "single_choice",
            "multiple_choice",
            "true_false",
            "fill_blank",
            "short_answer",
        ],
        "keyRules": [
            "gradingPolicy.revealMode 固定为 after_submit（作答期不判分不剧透，交卷后统一判分标红绿展开解析）。",
            "数学与科学符号优先用清晰 Unicode（x²、√3、∠C = 90°、≤、π、24/5），不要依赖未经渲染的原始 $...$ LaTeX。",
            "填空题用 {{blank:0}}、{{blank:1}} 占位，在 blanks[] 定义 index 与多等价 accept 数组，数值题可加 numericTolerance。",
            "简答/推导题设 answer.autoGradable=false、allowHandwritingDraft=true，并提供 referenceText 与 rubricPoints。",
            "阅读/听力一材多题先写入 materials[]，子题通过 materialId 关联，解析 evidence 引用 materialId + anchorIds 实现一键原文定位。",
            "听力题先调用 generate_listening_audio 自动生成带精确时间戳的音频与 material 对象，再嵌入 create_exam。",
            "矢量配图 figure.svg 仅使用白名单标签（svg/g/path/line/polyline/polygon/rect/circle/ellipse/text/tspan），建议 stroke='currentColor' 适配深浅色。",
        ],
        "minimalTemplate": {
            "schemaVersion": "1.0",
            "examId": "math-derivative-20261214",
            "title": "导数基础 3 题速测",
            "subtitle": "单选 + 填空 + 推导 · 满分 10 分",
            "subject": "math",
            "timeLimitSec": 600,
            "sections": [
                {
                    "id": "sec-1",
                    "title": "一、综合练习",
                    "questions": [
                        {
                            "id": "q1",
                            "number": 1,
                            "type": "single_choice",
                            "score": 2,
                            "materialId": None,
                            "stem": "函数 f(x) = x³ 在 x = 2 处的导数 f'(2) 等于？",
                            "options": [
                                {"key": "A", "text": "6"},
                                {"key": "B", "text": "8"},
                                {"key": "C", "text": "12"},
                                {"key": "D", "text": "16"},
                            ],
                            "answer": {"value": "C", "autoGradable": True},
                            "analysis": {
                                "summary": "由幂函数求导法则 f'(x) = 3x²，代入 x = 2 得 12。",
                                "detail": "f'(x) = 3x²，故 f'(2) = 3 × 2² = 12。",
                                "distractors": {
                                    "A": "误算为 3×2",
                                    "B": "代回了原函数值 f(2)=8",
                                    "D": "指数与系数混淆",
                                },
                                "knowledgeTags": ["幂函数求导"],
                            },
                        },
                        {
                            "id": "q2",
                            "number": 2,
                            "type": "fill_blank",
                            "score": 3,
                            "materialId": None,
                            "stem": "若 y = e^(2x)，则 y' = {{blank:0}}；在 x = 0 处的切线斜率为 {{blank:1}}。",
                            "blanks": [
                                {"index": 0, "label": "导函数", "accept": ["2e^(2x)", "2e^2x", "2*e^(2x)"]},
                                {"index": 1, "label": "切线斜率", "accept": ["2", "2.0"], "numericTolerance": 0.001},
                            ],
                            "allowHandwritingDraft": True,
                            "answer": {"blanks": [["2e^(2x)", "2e^2x"], ["2"]], "autoGradable": True},
                            "analysis": {
                                "summary": "链式法则求导得 2e^(2x)，x=0 时斜率为 2。",
                                "detail": "令 u=2x，dy/dx = e^u · 2 = 2e^(2x)，代入 x=0 得 2。",
                                "knowledgeTags": ["复合函数求导", "切线斜率"],
                            },
                        },
                        {
                            "id": "q3",
                            "number": 3,
                            "type": "short_answer",
                            "score": 5,
                            "materialId": None,
                            "stem": "求函数 f(x) = x³ - 3x 的单调区间与极值（支持手写推导留稿）。",
                            "allowHandwritingDraft": True,
                            "answer": {
                                "autoGradable": False,
                                "referenceText": "f'(x) = 3x² - 3 = 3(x-1)(x+1)。令 f'(x)=0 得 x=-1 或 x=1。单调递增区间为 (-∞, -1) 和 (1, +∞)，单调递减区间为 (-1, 1)。极大值 f(-1)=2，极小值 f(1)=-2。",
                                "rubricPoints": [
                                    {"id": "r1", "text": "正确求出导数 f'(x)=3x²-3 及驻点 x=±1", "points": 2},
                                    {"id": "r2", "text": "正确划分增减区间", "points": 2},
                                    {"id": "r3", "text": "准确给出极大值 2 与极小值 -2", "points": 1},
                                ],
                            },
                            "analysis": {
                                "summary": "先求导找驻点，再按导数正负判单调性与极值。",
                                "detail": "注意区分极值点（x=-1, 1）和极值（y=2, -2）。",
                                "knowledgeTags": ["导数与单调性", "极值判定"],
                            },
                        },
                    ],
                }
            ],
        },
    }
    if protocol_doc.is_file():
        result["referenceDocPath"] = str(protocol_doc)
    if include_full:
        schema_file = dirs["schema"] / "exam.schema.json"
        if schema_file.is_file():
            result["fullSchema"] = json.loads(schema_file.read_text(encoding="utf-8"))
    return result


def tool_create_exam(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    raw = args.get("exam")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"exam JSON 字符串解析失败: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("参数 exam 必须是 JSON 对象或合法 JSON 字符串")

    overwrite = bool(args.get("overwrite", True))
    port = int(args.get("port") or DEFAULT_PORT)

    exam = normalize_exam(raw)
    schema_path = dirs["schema"] / "exam.schema.json"
    errors, warnings = validate_exam(exam, schema_path=schema_path)
    if errors:
        return {
            "ok": False,
            "validationErrors": errors,
            "warnings": warnings,
            "hint": "请根据 validationErrors 修正试卷字段后重新调用 create_exam（可调用 get_exam_protocol 查看完整字段约束）。",
        }

    exam_id = str(exam["examId"])
    out_file = dirs["exams"] / f"{exam_id}.json"
    if out_file.exists() and not overwrite:
        return {
            "ok": False,
            "error": f"试卷 {exam_id} 已存在且 overwrite=false，请更换 examId 或设置 overwrite=true",
        }

    # Atomic write
    tmp_file = dirs["exams"] / f".{exam_id}.tmp"
    tmp_file.write_text(json.dumps(exam, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_file, out_file)

    server_info = ensure_web_server(port=port)
    urls = _build_exam_urls(exam_id, port=port)
    stats = summarize_exam_stats(exam)

    return {
        "ok": True,
        "examId": exam_id,
        "examPath": str(out_file),
        "localUrl": urls["localUrl"],
        "tabletUrls": urls["tabletUrls"],
        "server": {
            "port": server_info["port"],
            "alreadyRunning": server_info["alreadyRunning"],
            "startedNow": server_info["startedNow"],
        },
        "stats": stats,
        "warnings": warnings,
        "userMessageTips": (
            "直接把 localUrl（以及可选的 tabletUrls）以可点击链接发给用户即可，不要在聊天中提前泄露标准答案或听力原文。"
        ),
    }


def tool_list_exams(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    port = int(args.get("port") or DEFAULT_PORT)
    items: list[dict[str, Any]] = []
    for path in sorted(dirs["exams"].glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            eid = str(data.get("examId") or path.stem)
            stats = summarize_exam_stats(data)
            urls = _build_exam_urls(eid, port=port)
            items.append(
                {
                    "examId": eid,
                    "file": path.name,
                    "title": stats["title"],
                    "subject": stats["subject"],
                    "questionCount": stats["questionCount"],
                    "maxScore": stats["maxScore"],
                    "createdAt": data.get("createdAt", ""),
                    "localUrl": urls["localUrl"],
                    "tabletUrls": urls["tabletUrls"],
                }
            )
        except Exception:
            continue
    return {
        "ok": True,
        "count": len(items),
        "exams": items,
    }


def tool_delete_exam(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    eid = str(args.get("examId") or "").strip()
    if not eid or not SAFE_ID_RE.match(eid) or ".." in eid:
        raise ValueError("examId 不合法")
    allow_sample = bool(args.get("allowSample", False))
    target = dirs["exams"] / f"{eid}.json"
    if not target.is_file():
        # Fallback: scan by examId field
        found = None
        for p in dirs["exams"].glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                if d.get("examId") == eid:
                    found = p
                    break
            except Exception:
                continue
        if not found:
            return {"ok": False, "error": f"未找到试卷 {eid}"}
        target = found

    if target.name == "sample-mixed-exam.json" and not allow_sample:
        return {"ok": False, "error": "默认保护内置样卷 sample-mixed-exam.json；如确需删除请传 allowSample=true"}

    target.unlink()
    return {"ok": True, "deletedExamId": eid, "deletedFile": str(target)}


def tool_generate_listening_audio(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    exam_id = str(args.get("examId") or f"listening-{dt.datetime.now().strftime('%Y%m%d-%H%M')}")
    material_id = str(args.get("materialId") or "mat-listening-1")
    title = str(args.get("title") or "Listening Passage")
    instructions = str(args.get("instructions") or "")
    max_plays_raw = args.get("maxPlays", 1)
    max_plays = None if max_plays_raw is None else int(max_plays_raw)
    engine = str(args.get("engine") or "auto")
    blocks = args.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("blocks 必须是非空数组，每段包含 sentences[{anchorId, text}]")

    result = build_listening_material(
        media_dir=dirs["media"],
        exam_id=exam_id,
        material_id=material_id,
        title=title,
        blocks=blocks,
        instructions=instructions,
        max_plays=max_plays,
        engine=engine,
    )
    result["ok"] = True
    return result


def tool_get_submission(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    sub_dir = dirs["submissions"]
    exam_id = args.get("examId")
    filename = args.get("filename")

    target: Path | None = None
    if filename:
        cand = (sub_dir / str(filename)).resolve()
        if str(cand).startswith(str(sub_dir.resolve())) and cand.is_file():
            target = cand
    elif exam_id:
        matches = sorted(
            sub_dir.glob(f"{exam_id}_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            target = matches[0]
        else:
            # Check latest_submission.json too
            latest = sub_dir / "latest_submission.json"
            if latest.is_file():
                try:
                    d = json.loads(latest.read_text(encoding="utf-8"))
                    if d.get("examId") == exam_id:
                        target = latest
                except Exception:
                    pass
    else:
        latest = sub_dir / "latest_submission.json"
        if latest.is_file():
            target = latest

    if not target:
        return {
            "ok": False,
            "exists": False,
            "error": "尚未找到匹配的交卷记录。请让用户在答题卡点「交卷判分 → 回传 Agent → 一键直传本地服务」。",
        }

    data = json.loads(target.read_text(encoding="utf-8"))
    draft_paths = [
        {"questionId": it.get("questionId"), "number": it.get("number"), "pngPath": it.get("handwritingDraftPngPath")}
        for it in data.get("items") or []
        if isinstance(it, dict) and it.get("handwritingDraftPngPath")
    ]
    focus_items = [
        it
        for it in data.get("items") or []
        if isinstance(it, dict)
        and (
            it.get("status") in ("wrong", "partial", "unanswered", "manual_pending")
            or it.get("flagged")
        )
    ]

    # Attach matching exam path for reference lookup if needed
    eid = data.get("examId")
    exam_file = dirs["exams"] / f"{eid}.json" if eid else None
    exam_path = str(exam_file) if (exam_file and exam_file.is_file()) else None

    return {
        "ok": True,
        "exists": True,
        "submissionFile": str(target),
        "examId": eid,
        "examPath": exam_path,
        "submittedAt": data.get("submittedAt"),
        "elapsedSec": data.get("elapsedSec"),
        "scoreSummary": data.get("scoreSummary"),
        "sectionStats": data.get("sectionStats"),
        "knowledgeWeakness": data.get("knowledgeWeakness"),
        "focusItems": focus_items,
        "allItemsCount": len(data.get("items") or []),
        "handwritingDraftPngs": draft_paths,
        "markdownSummary": data.get("markdownSummary", ""),
    }


def tool_list_submissions(args: dict[str, Any]) -> dict[str, Any]:
    dirs = _dirs()
    limit = max(1, min(50, int(args.get("limit") or 20)))
    sub_dir = dirs["submissions"]
    files = sorted(
        [p for p in sub_dir.glob("*.json") if p.name != "latest_submission.json"],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    rows: list[dict[str, Any]] = []
    for p in files[:limit]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            ss = d.get("scoreSummary") or {}
            counts = ss.get("counts") or {}
            rows.append(
                {
                    "filename": p.name,
                    "path": str(p),
                    "examId": d.get("examId"),
                    "submittedAt": d.get("submittedAt"),
                    "earned": ss.get("earned"),
                    "maxAutoScore": ss.get("maxAutoScore"),
                    "maxTotalScore": ss.get("maxTotalScore"),
                    "accuracyPercent": ss.get("accuracyPercent"),
                    "wrongCount": counts.get("wrong", 0),
                    "manualPendingCount": counts.get("manual_pending", 0),
                }
            )
        except Exception:
            continue
    return {
        "ok": True,
        "count": len(rows),
        "submissions": rows,
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "ensure_server",
        "description": "确保本地 Web 答题卡服务（默认端口 18765）处于运行状态；如未启动会自动在后台拉起，并返回电脑和鸿蒙平板可访问的地址。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "port": {"type": "integer", "description": "可选端口号，默认 18765", "default": 18765}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_exam_protocol",
        "description": "获取统一试卷协议 v1.0 的出卷规范、题型速查和最小完整模板；在首次出卷不确定字段名时先调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "includeFullSchema": {
                    "type": "boolean",
                    "description": "是否附带完整 exam.schema.json（默认 false，精简模板已足够）",
                    "default": False,
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "create_exam",
        "description": "校验并保存一份自定义试卷 JSON 到本地题库，自动确保 Web 答题卡服务已启动，并返回可直接点击进入作答的链接（含 PC 地址与鸿蒙平板地址）。",
        "inputSchema": {
            "type": "object",
            "required": ["exam"],
            "properties": {
                "exam": {
                    "description": "符合统一试卷协议 v1.0 的试卷 JSON 对象（或 JSON 字符串）。支持 single_choice / multiple_choice / true_false / fill_blank / short_answer，及阅读/听力材料、纯矢量 SVG 图、手写草稿。",
                    "oneOf": [{"type": "object"}, {"type": "string"}],
                },
                "overwrite": {
                    "type": "boolean",
                    "description": "若同 examId 已存在是否覆盖（默认 true）",
                    "default": True,
                },
                "port": {
                    "type": "integer",
                    "description": "可选端口号，默认 18765",
                    "default": 18765,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_exams",
        "description": "列出本地题库 exams/ 中所有试卷及其直达答题链接。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "port": {"type": "integer", "default": 18765}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "delete_exam",
        "description": "按 examId 删除本地题库中的指定试卷（默认保护内置样卷）。仅在用户明确要求删除时调用。",
        "inputSchema": {
            "type": "object",
            "required": ["examId"],
            "properties": {
                "examId": {"type": "string", "description": "要删除的试卷 examId"},
                "allowSample": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "generate_listening_audio",
        "description": "将听力脚本（分段/多说话人/分句）合成为本地 WAV 音频并自动计算每句精确起止时间戳，返回可直接放进 create_exam.materials[] 的听力材料对象。",
        "inputSchema": {
            "type": "object",
            "required": ["examId", "blocks"],
            "properties": {
                "examId": {"type": "string", "description": "所属试卷 examId，用于音频文件命名"},
                "materialId": {"type": "string", "default": "mat-listening-1"},
                "title": {"type": "string", "default": "Listening Passage"},
                "instructions": {"type": "string", "default": ""},
                "maxPlays": {"type": ["integer", "null"], "default": 1},
                "engine": {
                    "type": "string",
                    "enum": ["auto", "edge_tts", "windows_sapi"],
                    "default": "auto",
                },
                "blocks": {
                    "type": "array",
                    "description": "分段列表，每段含 blockId、speaker、可选 voice（如 en_female / en_male / zh_female / zh_male 或 Edge 完整 voice 名）与 sentences[{anchorId, text}]",
                    "items": {
                        "type": "object",
                        "required": ["sentences"],
                        "properties": {
                            "blockId": {"type": "string"},
                            "label": {"type": "string"},
                            "speaker": {"type": "string"},
                            "voice": {"type": "string"},
                            "rate": {"type": "string"},
                            "sentences": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "required": ["text"],
                                    "properties": {
                                        "anchorId": {"type": "string"},
                                        "text": {"type": "string"},
                                        "voice": {"type": "string"},
                                        "rate": {"type": "string"},
                                        "pauseAfterSec": {"type": "number"},
                                    },
                                },
                            },
                        },
                    },
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_submission",
        "description": "读取用户在答题卡交卷回传的最新（或指定）作答结果，包括得分统计、薄弱知识点、错题/标疑题/待批改主观题清单、Markdown 摘要及手写草稿 PNG 路径。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "examId": {"type": "string", "description": "可选：按 examId 查找最近一次交卷"},
                "filename": {"type": "string", "description": "可选：按具体提交文件名读取"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_submissions",
        "description": "按时间倒序列出历史交卷记录，用于追踪多轮练习的错题与进步趋势。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50}
            },
            "additionalProperties": False,
        },
    },
]

HANDLERS = {
    "ensure_server": tool_ensure_server,
    "get_exam_protocol": tool_get_exam_protocol,
    "create_exam": tool_create_exam,
    "list_exams": tool_list_exams,
    "delete_exam": tool_delete_exam,
    "generate_listening_audio": tool_generate_listening_audio,
    "get_submission": tool_get_submission,
    "list_submissions": tool_list_submissions,
}


# ---------------------------------------------------------------------------
# Minimal Zero-Dependency MCP stdio Transport (JSON-RPC 2.0)
# ---------------------------------------------------------------------------

def _read_message() -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message from stdin. Returns (msg, use_content_length_framing)."""
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        # Handle optional LSP-style Content-Length framing transparently
        if stripped.lower().startswith(b"content-length:"):
            content_length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin.readline()
                if not hdr or hdr.strip() == b"":
                    break
            body = stdin.read(content_length)
            return json.loads(body.decode("utf-8")), True
        # Standard MCP stdio transport: newline-delimited JSON
        return json.loads(stripped.decode("utf-8")), False


def _write_message(msg: dict[str, Any], use_content_length: bool = False) -> None:
    payload = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    stdout = sys.stdout.buffer
    if use_content_length:
        header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
        stdout.write(header + payload)
    else:
        stdout.write(payload + b"\n")
    stdout.flush()


def _handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    # Notifications have no id and must not receive a response
    if req_id is None:
        return None

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or "2024-11-05")
        chosen_ver = client_ver if client_ver in SUPPORTED_MCP_VERSIONS else "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": chosen_ver,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
                "instructions": (
                    "本地交互式答题卡插件：用户要练习或出题时，按 v1.0 协议构造试卷并调用 create_exam，"
                    "工具会自动校验、落盘并确保本地服务运行，返回 PC 与鸿蒙平板直达链接。"
                    "发链接给用户时禁止提前泄露答案或听力原文；用户交卷回传后调用 get_submission 讲评错题与批改手写稿。"
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments") or {}
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except Exception:
                tool_args = {}
        handler = HANDLERS.get(str(tool_name))
        if not handler:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }
        try:
            res = handler(tool_args)
            is_error = isinstance(res, dict) and res.get("ok") is False
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}
                    ],
                    "isError": is_error,
                },
            }
        except Exception as exc:
            err_payload = {"ok": False, "error": str(exc)}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(err_payload, ensure_ascii=False, indent=2)}
                    ],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> int:
    while True:
        try:
            msg, framed = _read_message()
        except json.JSONDecodeError as exc:
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            )
            continue
        except KeyboardInterrupt:
            break
        except Exception as exc:
            sys.stderr.write(f"[exam-sheet mcp] read error: {exc}\n")
            sys.stderr.flush()
            break

        if msg is None:
            break

        resp = _handle_request(msg)
        if resp is not None:
            _write_message(resp, use_content_length=framed)
    return 0


if __name__ == "__main__":
    sys.exit(serve_stdio())
