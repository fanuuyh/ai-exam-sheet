#!/usr/bin/env python3
"""
OpenBot Exam Sheet — 轻量零依赖本地 Web 服务（支持 PC + 鸿蒙平板直连）

功能：
1. 静态提供自包含答题卡 web/answer-sheet.html 与音频/图片素材 media/*（完整支持 HTTP Range，保证听力音频精准秒跳）
2. 读取 exams/*.json 试卷列表与详情，便于后续出卷 Skill 写入即刷新
3. GET/PUT /api/state/<examId> 同步 PC 与鸿蒙平板的作答进度与手写墨迹
4. POST /api/submit 一键回传 Agent：落盘 submissions/<examId>_<ts>.json、latest_submission.json、latest_summary.md 与手写草稿图
5. GET /api/network-info 返回本机局域网 / USB 共享网络 IP，便于鸿蒙平板浏览器直连
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import io
import ipaddress
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE lines from an optional local .env file without overriding OS env."""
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


_SCRIPT_DIR = Path(__file__).resolve().parent
_load_dotenv(_SCRIPT_DIR / ".env")

BASE_DIR = Path(os.environ.get("EXAM_SHEET_HOME") or _SCRIPT_DIR).expanduser().resolve()
DEFAULT_HOST = os.environ.get("EXAM_SHEET_HOST", "0.0.0.0")
DEFAULT_PORT = int(os.environ.get("EXAM_SHEET_PORT", "18765"))
WEB_DIR = BASE_DIR / "web"
EXAMS_DIR = BASE_DIR / "exams"
MEDIA_DIR = BASE_DIR / "media"
STATE_DIR = BASE_DIR / "state"
SUBMISSIONS_DIR = BASE_DIR / "submissions"
DRAFTS_DIR = SUBMISSIONS_DIR / "drafts"
SCHEMA_DIR = BASE_DIR / "schema"

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


def ensure_dirs() -> None:
    for d in (WEB_DIR, EXAMS_DIR, MEDIA_DIR, STATE_DIR, SUBMISSIONS_DIR, DRAFTS_DIR, SCHEMA_DIR):
        d.mkdir(parents=True, exist_ok=True)


def safe_id(raw: str) -> str | None:
    cleaned = unquote(raw).strip()
    if not cleaned or not SAFE_ID_RE.match(cleaned) or ".." in cleaned:
        return None
    return cleaned


VIRTUAL_ADAPTER_KEYWORDS = (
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


def _is_ignored_ip(addr: str) -> bool:
    return (
        not addr
        or addr.startswith("127.")
        or addr.startswith("169.254.")
        or addr.startswith("198.18.")
        or addr.startswith("198.19.")
    )


def _is_cgnat(addr: str) -> bool:
    try:
        return ipaddress.IPv4Address(addr) in ipaddress.IPv4Network("100.64.0.0/10")
    except ValueError:
        return False


def _detect_windows_adapter_ips() -> list[tuple[int, str]]:
    """Parse ipconfig on Windows so Wi-Fi/LAN comes first and VMware/proxy adapters are skipped."""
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

    found: list[tuple[int, str]] = []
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
        if _is_ignored_ip(addr) or addr in seen:
            continue
        hdr_lower = current_header.lower()
        if any(kw in hdr_lower for kw in VIRTUAL_ADAPTER_KEYWORDS):
            continue
        seen.add(addr)
        if "tailscale" in hdr_lower or _is_cgnat(addr):
            prio = 2
        elif "wireless" in hdr_lower or "wi-fi" in hdr_lower or "wlan" in hdr_lower or "无线" in current_header:
            prio = 0
        else:
            prio = 1
        found.append((prio, addr))
    found.sort(key=lambda item: (item[0], item[1]))
    return found


def detect_local_ips() -> list[str]:
    win_ips = [ip for _, ip in _detect_windows_adapter_ips()]
    if win_ips:
        return win_ips

    ips: list[str] = []
    # Primary outbound interface guess
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            primary = s.getsockname()[0]
            if not _is_ignored_ip(primary):
                ips.append(primary)
    except OSError:
        pass
    # All host IPv4 addresses (includes USB RNDIS / hotspot / LAN adapters)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if not _is_ignored_ip(addr) and addr not in ips:
                ips.append(addr)
    except OSError:
        pass
    return ips


def detect_mdns_url(port: int) -> str | None:
    try:
        host = socket.gethostname().strip().lower()
        if host and re.match(r"^[a-z0-9-]+$", host):
            return f"http://{host}.local:{port}/"
    except Exception:
        pass
    return None


def list_exams() -> list[dict[str, Any]]:
    ranked: list[tuple[int, float, dict[str, Any]]] = []
    for path in EXAMS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            st = path.stat()
            q_count = sum(len(sec.get("questions", [])) for sec in data.get("sections", []))
            max_score = sum(
                float(q.get("score", 0))
                for sec in data.get("sections", [])
                for q in sec.get("questions", [])
            )
            exam_id = data.get("examId") or path.stem
            is_builtin_sample = exam_id == "demo-mixed-2026-01" and path.name == "sample-mixed-exam.json"
            updated_at = dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds")
            entry = {
                "examId": exam_id,
                "file": path.name,
                "title": data.get("title") or path.stem,
                "subtitle": data.get("subtitle", ""),
                "subject": data.get("subject", "general"),
                "questionCount": q_count,
                "maxScore": max_score,
                "createdAt": data.get("createdAt", ""),
                "updatedAt": updated_at,
                "mtime": round(st.st_mtime, 3),
                "isSample": is_builtin_sample,
            }
            ranked.append((1 if is_builtin_sample else 0, -st.st_mtime, entry))
        except Exception:
            continue
    ranked.sort(key=lambda item: (item[0], item[1], item[2]["examId"]))
    return [item[2] for item in ranked]


def render_qr_svg(text: str) -> bytes | None:
    try:
        import qrcode  # type: ignore[import-not-found]
        import qrcode.image.svg  # type: ignore[import-not-found]
    except Exception:
        return None
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()


def find_exam_file(exam_id: str) -> Path | None:
    direct = EXAMS_DIR / f"{exam_id}.json"
    if direct.is_file():
        return direct
    for path in EXAMS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("examId") == exam_id:
                return path
        except Exception:
            continue
    return None


class ExamRequestHandler(BaseHTTPRequestHandler):
    server_version = "OpenBotExamSheet/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, max_bytes: int = 25 * 1024 * 1024) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > max_bytes:
            raise ValueError(f"Invalid Content-Length: {length}")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file_with_range(self, file_path: Path, content_type: str | None = None) -> None:
        if not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return

        total_size = file_path.stat().st_size
        ctype = content_type or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"

        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            spec = range_header[6:].split(",")[0].strip()
            start_s, _, end_s = spec.partition("-")
            try:
                if start_s == "":
                    suffix = int(end_s)
                    start = max(0, total_size - suffix)
                    end = total_size - 1
                else:
                    start = int(start_s)
                    end = int(end_s) if end_s else total_size - 1
                if start < 0 or end >= total_size or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{total_size}")
                    self.end_headers()
                    return
            except ValueError:
                self.send_error(HTTPStatus.BAD_REQUEST, "Malformed Range header")
                return

            chunk_len = end - start + 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
            self.send_header("Content-Length", str(chunk_len))
            self.end_headers()
            with file_path.open("rb") as f:
                f.seek(start)
                remaining = chunk_len
                while remaining > 0:
                    buf = f.read(min(65536, remaining))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    remaining -= len(buf)
            return

        self.send_response(HTTPStatus.OK)
        self._send_cors_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total_size))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        with file_path.open("rb") as f:
            while True:
                buf = f.read(65536)
                if not buf:
                    break
                self.wfile.write(buf)

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html", "/answer-sheet.html"):
            self._serve_file_with_range(WEB_DIR / "answer-sheet.html", "text/html")
            return

        if path == "/manifest.webmanifest":
            self._serve_file_with_range(WEB_DIR / "manifest.webmanifest", "application/manifest+json")
            return

        if path in ("/icon-192.png", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"):
            self._serve_file_with_range(WEB_DIR / "icon-192.png", "image/png")
            return

        if path == "/icon-512.png":
            self._serve_file_with_range(WEB_DIR / "icon-512.png", "image/png")
            return

        if path in ("/icon.svg", "/favicon.svg"):
            self._serve_file_with_range(WEB_DIR / "icon.svg", "image/svg+xml")
            return

        if path == "/favicon.ico":
            self._serve_file_with_range(WEB_DIR / "favicon.ico", "image/x-icon")
            return

        if path == "/api/qr.svg":
            qs = parse_qs(parsed.query)
            target_text = (qs.get("text") or [""])[0].strip()
            if not target_text or len(target_text) > 512 or not target_text.startswith(("http://", "https://")):
                self._send_json({"error": "invalid text parameter"}, HTTPStatus.BAD_REQUEST)
                return
            svg_bytes = render_qr_svg(target_text)
            if not svg_bytes:
                self._send_json({"error": "qr generator unavailable"}, HTTPStatus.NOT_IMPLEMENTED)
                return
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(svg_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(svg_bytes)
            return

        if path == "/api/health":
            self._send_json({"ok": True, "service": "openbot-exam-sheet", "version": "1.1"})
            return

        if path == "/api/network-info":
            port = self.server.server_port
            ips = detect_local_ips()
            lan_urls = [f"http://{ip}:{port}/" for ip in ips]
            mdns_url = detect_mdns_url(port)
            self._send_json(
                {
                    "port": port,
                    "localUrl": f"http://127.0.0.1:{port}/",
                    "primaryLanUrl": lan_urls[0] if lan_urls else f"http://127.0.0.1:{port}/",
                    "mdnsUrl": mdns_url,
                    "lanUrls": lan_urls,
                    "harmonyDesktopHint": (
                        "鸿蒙平板一键桌面图标：在华为浏览器打开上方局域网地址（或先试 .local 域名）"
                        " → 点右上角「···」→「添加到桌面」；之后点桌面「答题卡」图标即全屏进入最新试卷。"
                    ),
                    "harmonyUsbHint": (
                        f"备选：USB 共享网络打开对应地址；或开启开发者调试后执行 hdc rport tcp:{port} tcp:{port}，"
                        f"平板浏览器访问 http://127.0.0.1:{port}/"
                    ),
                }
            )
            return

        if path == "/api/exams":
            exams = list_exams()
            self._send_json({"exams": exams, "latestExamId": exams[0]["examId"] if exams else None})
            return

        if path.startswith("/api/exams/"):
            eid = safe_id(path[len("/api/exams/") :])
            if not eid:
                self._send_json({"error": "invalid examId"}, HTTPStatus.BAD_REQUEST)
                return
            exam_file = find_exam_file(eid)
            if not exam_file:
                self._send_json({"error": "exam not found"}, HTTPStatus.NOT_FOUND)
                return
            self._serve_file_with_range(exam_file, "application/json")
            return

        if path.startswith("/api/state/"):
            eid = safe_id(path[len("/api/state/") :])
            if not eid:
                self._send_json({"error": "invalid examId"}, HTTPStatus.BAD_REQUEST)
                return
            st_file = STATE_DIR / f"{eid}.state.json"
            if not st_file.is_file():
                self._send_json({"exists": False, "state": None})
                return
            data = json.loads(st_file.read_text(encoding="utf-8"))
            self._send_json({"exists": True, "state": data})
            return

        if path == "/api/submissions/latest":
            latest = SUBMISSIONS_DIR / "latest_submission.json"
            if not latest.is_file():
                self._send_json({"exists": False})
                return
            self._serve_file_with_range(latest, "application/json")
            return

        if path.startswith("/media/"):
            rel = unquote(path[len("/media/") :]).lstrip("/\\")
            target = (MEDIA_DIR / rel).resolve()
            if not str(target).startswith(str(MEDIA_DIR.resolve())):
                self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
                return
            self._serve_file_with_range(target)
            return

        if path.startswith("/schema/"):
            rel = unquote(path[len("/schema/") :]).lstrip("/\\")
            target = (SCHEMA_DIR / rel).resolve()
            if not str(target).startswith(str(SCHEMA_DIR.resolve())):
                self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
                return
            self._serve_file_with_range(target, "application/json")
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/state/"):
            eid = safe_id(path[len("/api/state/") :])
            if not eid:
                self._send_json({"error": "invalid examId"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            st_file = STATE_DIR / f"{eid}.state.json"
            body["serverSavedAt"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            st_file.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
            self._send_json({"ok": True, "examId": eid, "serverSavedAt": body["serverSavedAt"]})
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/submit":
            try:
                payload = self._read_json_body()
            except Exception as exc:
                self._send_json({"error": f"invalid json: {exc}"}, HTTPStatus.BAD_REQUEST)
                return

            eid = safe_id(str(payload.get("examId", "unknown"))) or "unknown"
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            saved_drafts: list[str] = []

            # Persist any inline handwriting draft PNGs as separate files for easy Agent vision inspection
            for item in payload.get("items", []):
                data_url = item.get("handwritingDraftDataUrl")
                if isinstance(data_url, str) and data_url.startswith("data:image/png;base64,"):
                    b64 = data_url.split(",", 1)[1]
                    try:
                        raw_png = base64.b64decode(b64)
                        q_id = safe_id(str(item.get("questionId", "q"))) or "q"
                        draft_name = f"{eid}_{ts}_{q_id}.png"
                        draft_path = DRAFTS_DIR / draft_name
                        draft_path.write_bytes(raw_png)
                        item["handwritingDraftPngPath"] = str(draft_path)
                        item["handwritingDraftDataUrl"] = None
                        saved_drafts.append(str(draft_path))
                    except Exception:
                        pass

            out_json = SUBMISSIONS_DIR / f"{eid}_{ts}.json"
            latest_json = SUBMISSIONS_DIR / "latest_submission.json"
            latest_md = SUBMISSIONS_DIR / "latest_summary.md"

            serialized = json.dumps(payload, ensure_ascii=False, indent=2)
            out_json.write_text(serialized, encoding="utf-8")
            latest_json.write_text(serialized, encoding="utf-8")

            md_text = str(payload.get("markdownSummary") or "")
            if md_text:
                latest_md.write_text(md_text, encoding="utf-8")

            self._send_json(
                {
                    "ok": True,
                    "submissionPath": str(out_json),
                    "latestJsonPath": str(latest_json),
                    "latestMarkdownPath": str(latest_md),
                    "savedDraftPngs": saved_drafts,
                }
            )
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")


def main() -> int:
    parser = argparse.ArgumentParser(description="AI Exam Sheet 轻量本地 Web 答题卡服务")
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help="监听地址（默认读 EXAM_SHEET_HOST 或 0.0.0.0，支持平板局域网/USB 共享直连）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="监听端口（默认读 EXAM_SHEET_PORT 或 18765）",
    )
    parser.add_argument("--quiet", action="store_true", help="隐藏普通访问日志")
    args = parser.parse_args()

    ensure_dirs()
    try:
        server = ThreadingHTTPServer((args.host, args.port), ExamRequestHandler)
    except OSError:
        # Exit cleanly when another instance of this service is already listening on the port
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{args.port}/api/health", timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("ok") and data.get("service") == "openbot-exam-sheet":
                    if not args.quiet:
                        print(f"[AI Exam Sheet] Already running on port {args.port}.", flush=True)
                    return 0
        except Exception:
            pass
        raise
    server.quiet = args.quiet  # type: ignore[attr-defined]
    ips = detect_local_ips()
    print(f"[AI Exam Sheet] Running at http://127.0.0.1:{args.port}/", flush=True)
    for ip in ips:
        print(f"[AI Exam Sheet] LAN / USB Tablet URL: http://{ip}:{args.port}/", flush=True)
    print(f"[AI Exam Sheet] Exams dir: {EXAMS_DIR}", flush=True)
    print(f"[AI Exam Sheet] Submissions dir: {SUBMISSIONS_DIR}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[AI Exam Sheet] Stopped.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
