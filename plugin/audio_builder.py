#!/usr/bin/env python3
"""
Listening Audio Builder for Exam Sheet Plugin.

Synthesizes multi-speaker listening audio from structured blocks/sentences,
computes exact per-sentence [startSec, endSec] timestamps, writes a uniform WAV
into media/<filename>.wav, and returns a ready-to-embed v1.0 listening material.

Engine priority:
1. edge_tts + ffmpeg (natural neural voices; requires network + edge_tts + ffmpeg)
2. Windows offline SAPI via PowerShell System.Speech (100% offline fallback)
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9._-]+")

DEFAULT_VOICES = {
    "en_female": "en-US-JennyNeural",
    "en_male": "en-US-GuyNeural",
    "en_uk_female": "en-GB-SoniaNeural",
    "en_uk_male": "en-GB-RyanNeural",
    "zh_female": "zh-CN-XiaoxiaoNeural",
    "zh_male": "zh-CN-YunxiNeural",
}


def _find_ffmpeg() -> str | None:
    for env_key in ("EXAM_SHEET_FFMPEG", "FFMPEG_PATH"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            p = Path(raw).expanduser()
            if p.is_file():
                return str(p)
    found = shutil.which("ffmpeg")
    if found:
        return found
    py_dir = Path(sys.executable).resolve().parent
    for candidate in (
        py_dir / "ffmpeg.exe",
        py_dir / "Scripts" / "ffmpeg.exe",
        py_dir / "ffmpeg",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _detect_language(text: str) -> str:
    zh_chars = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return "zh" if zh_chars >= max(2, len(text) // 6) else "en"


def _resolve_voice(voice: str | None, speaker_idx: int, sample_text: str) -> str:
    if voice:
        if voice in DEFAULT_VOICES:
            return DEFAULT_VOICES[voice]
        return voice
    lang = _detect_language(sample_text)
    if lang == "zh":
        return DEFAULT_VOICES["zh_female" if speaker_idx % 2 == 0 else "zh_male"]
    return DEFAULT_VOICES["en_female" if speaker_idx % 2 == 0 else "en_male"]


def _convert_to_pcm_wav(ffmpeg_path: str, src: Path, dst: Path, sample_rate: int = 24000) -> None:
    cmd = [
        ffmpeg_path,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-sample_fmt",
        "s16",
        str(dst),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


async def _synth_edge_tts(
    items: list[dict[str, Any]],
    tmp_dir: Path,
    ffmpeg_path: str,
) -> list[Path]:
    import edge_tts  # type: ignore

    # Clear proxy env vars temporarily if direct connection preferred
    wav_paths: list[Path] = []
    for idx, item in enumerate(items):
        mp3_path = tmp_dir / f"seg_{idx:04d}.mp3"
        wav_path = tmp_dir / f"seg_{idx:04d}.wav"
        comm = edge_tts.Communicate(
            text=item["text"],
            voice=item["voice"],
            rate=item.get("rate") or "+0%",
        )
        await comm.save(str(mp3_path))
        _convert_to_pcm_wav(ffmpeg_path, mp3_path, wav_path, sample_rate=24000)
        wav_paths.append(wav_path)
    return wav_paths


def _synth_windows_sapi(items: list[dict[str, Any]], tmp_dir: Path) -> list[Path]:
    """Offline fallback using built-in Windows System.Speech."""
    manifest_path = tmp_dir / "sapi_jobs.json"
    jobs = []
    wav_paths: list[Path] = []
    for idx, item in enumerate(items):
        out_wav = tmp_dir / f"seg_{idx:04d}.wav"
        wav_paths.append(out_wav)
        lang = _detect_language(item["text"])
        jobs.append(
            {
                "text": item["text"],
                "lang": lang,
                "out": str(out_wav),
            }
        )
    manifest_path.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")

    ps_script = r"""
Add-Type -AssemblyName System.Speech
$jobs = Get-Content -Raw -Encoding UTF8 $args[0] | ConvertFrom-Json
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = $synth.GetInstalledVoices() | Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo }
$enVoice = ($voices | Where-Object { $_.Culture.Name -like 'en*' } | Select-Object -First 1).Name
$zhVoice = ($voices | Where-Object { $_.Culture.Name -like 'zh*' } | Select-Object -First 1).Name
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($j in $jobs) {
    if ($j.lang -eq 'zh' -and $zhVoice) { $synth.SelectVoice($zhVoice) }
    elseif ($j.lang -eq 'en' -and $enVoice) { $synth.SelectVoice($enVoice) }
    $synth.Rate = 0
    $synth.SetOutputToWaveFile($j.out, $fmt)
    $synth.Speak($j.text)
    $synth.SetOutputToNull()
}
$synth.Dispose()
"""
    ps_file = tmp_dir / "run_sapi.ps1"
    ps_file.write_text(ps_script, encoding="utf-8")
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file), str(manifest_path)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    return wav_paths


def build_listening_material(
    media_dir: Path,
    exam_id: str,
    material_id: str,
    title: str,
    blocks: list[dict[str, Any]],
    instructions: str = "",
    max_plays: int | None = 1,
    engine: str = "auto",
    default_pause_sec: float = 0.45,
    turn_pause_sec: float = 0.75,
) -> dict[str, Any]:
    """
    Synthesize listening WAV and return:
    {
      "engineUsed": "edge_tts" | "windows_sapi",
      "audioFilePath": "...",
      "audioSrc": "/media/...",
      "durationSec": 32.4,
      "material": { ... complete v1.0 material object ... }
    }
    """
    media_dir.mkdir(parents=True, exist_ok=True)
    clean_eid = SAFE_ID_RE.sub("-", exam_id).strip("-") or "exam"
    clean_mid = SAFE_ID_RE.sub("-", material_id).strip("-") or "listening"
    filename = f"{clean_eid}_{clean_mid}.wav"
    out_wav_path = media_dir / filename

    # Flatten sentences while preserving block membership
    speaker_map: dict[str, int] = {}
    flat_items: list[dict[str, Any]] = []
    for b_idx, blk in enumerate(blocks):
        speaker = str(blk.get("speaker") or f"Speaker {b_idx + 1}")
        if speaker not in speaker_map:
            speaker_map[speaker] = len(speaker_map)
        sp_idx = speaker_map[speaker]
        blk_voice = blk.get("voice")
        blk_rate = blk.get("rate") or "+0%"
        sents = blk.get("sentences") or []
        for s_idx, sent in enumerate(sents):
            text = str(sent.get("text") or "").strip()
            if not text:
                continue
            anchor_id = str(sent.get("anchorId") or f"{material_id}-b{b_idx + 1}-s{s_idx + 1}")
            voice = _resolve_voice(sent.get("voice") or blk_voice, sp_idx, text)
            is_last_in_block = s_idx == len(sents) - 1
            pause = sent.get("pauseAfterSec")
            if pause is None:
                pause = turn_pause_sec if is_last_in_block else default_pause_sec
            flat_items.append(
                {
                    "b_idx": b_idx,
                    "anchorId": anchor_id,
                    "text": text,
                    "voice": voice,
                    "rate": sent.get("rate") or blk_rate,
                    "pauseAfterSec": max(0.0, float(pause)),
                }
            )

    if not flat_items:
        raise ValueError("blocks 中没有可合成的有效句子文本")

    engine_used = ""
    fallback_note = ""

    with tempfile.TemporaryDirectory(prefix="exam_tts_") as td:
        tmp_dir = Path(td)
        wav_paths: list[Path] | None = None

        if engine in ("auto", "edge_tts"):
            ffmpeg_path = _find_ffmpeg()
            if ffmpeg_path:
                try:
                    import edge_tts  # noqa: F401
                    wav_paths = asyncio.run(_synth_edge_tts(flat_items, tmp_dir, ffmpeg_path))
                    engine_used = "edge_tts"
                except Exception as exc:
                    if engine == "edge_tts":
                        raise RuntimeError(f"edge_tts 合成失败: {exc}") from exc
                    fallback_note = f"edge_tts 不可用（{exc}），已自动切换本机离线语音合成"
            elif engine == "edge_tts":
                raise RuntimeError("未找到 ffmpeg，无法转换 edge_tts 音频")
            else:
                fallback_note = "未找到 ffmpeg，已自动切换本机离线语音合成"

        if wav_paths is None:
            if os.name != "nt":
                raise RuntimeError("当前非 Windows 环境且 edge_tts 不可用，无法合成音频")
            wav_paths = _synth_windows_sapi(flat_items, tmp_dir)
            engine_used = "windows_sapi"

        # Concatenate into uniform 24kHz mono 16-bit WAV and record exact timestamps
        target_rate = 24000
        target_channels = 1
        target_sampwidth = 2
        frames_written = 0

        # Read format of first wav to stay exact
        with wave.open(str(wav_paths[0]), "rb") as w0:
            target_rate = w0.getframerate()
            target_channels = w0.getnchannels()
            target_sampwidth = w0.getsampwidth()

        per_item_ranges: list[tuple[float, float]] = []
        with wave.open(str(out_wav_path), "wb") as out_w:
            out_w.setnchannels(target_channels)
            out_w.setsampwidth(target_sampwidth)
            out_w.setframerate(target_rate)

            for idx, (item, wp) in enumerate(zip(flat_items, wav_paths)):
                start_sec = round(frames_written / target_rate, 2)
                with wave.open(str(wp), "rb") as in_w:
                    raw = in_w.readframes(in_w.getnframes())
                    n_frames = in_w.getnframes()
                out_w.writeframes(raw)
                frames_written += n_frames
                end_sec = round(frames_written / target_rate, 2)
                per_item_ranges.append((start_sec, end_sec))

                # Append pause except after final sentence
                if idx < len(flat_items) - 1 and item["pauseAfterSec"] > 0:
                    silence_frames = int(round(item["pauseAfterSec"] * target_rate))
                    out_w.writeframes(b"\x00" * silence_frames * target_channels * target_sampwidth)
                    frames_written += silence_frames

        total_duration = round(frames_written / target_rate, 2)

    # Reconstruct clean v1.0 blocks with exact timestamps
    out_blocks: list[dict[str, Any]] = []
    item_cursor = 0
    for b_idx, blk in enumerate(blocks):
        out_sents: list[dict[str, Any]] = []
        while item_cursor < len(flat_items) and flat_items[item_cursor]["b_idx"] == b_idx:
            it = flat_items[item_cursor]
            st, ed = per_item_ranges[item_cursor]
            out_sents.append(
                {
                    "anchorId": it["anchorId"],
                    "text": it["text"],
                    "startSec": st,
                    "endSec": ed,
                }
            )
            item_cursor += 1
        if not out_sents:
            continue
        blk_obj: dict[str, Any] = {
            "blockId": str(blk.get("blockId") or f"b{b_idx + 1}"),
            "sentences": out_sents,
            "startSec": out_sents[0]["startSec"],
            "endSec": out_sents[-1]["endSec"],
        }
        if blk.get("label"):
            blk_obj["label"] = str(blk["label"])
        if blk.get("speaker"):
            blk_obj["speaker"] = str(blk["speaker"])
        out_blocks.append(blk_obj)

    material: dict[str, Any] = {
        "id": material_id,
        "kind": "listening",
        "title": title,
        "hideTextUntilSubmit": True,
        "audio": {
            "src": f"/media/{filename}",
            "durationSec": total_duration,
            "maxPlays": max_plays,
            "label": f"{title}（{total_duration} 秒）",
        },
        "blocks": out_blocks,
    }
    if instructions:
        material["instructions"] = instructions

    return {
        "engineUsed": engine_used,
        "fallbackNote": fallback_note,
        "audioFilePath": str(out_wav_path),
        "audioSrc": f"/media/{filename}",
        "durationSec": total_duration,
        "material": material,
    }
