import os
import re
import json
import shutil
import subprocess
import tempfile
import urllib.request
import urllib.error
from pathlib import Path


ELEVENLABS_BASE = "https://api.elevenlabs.io/v1"


def parse_scene_plan(text):
    pattern = re.compile(
        r"(?im)^\s*Scene\s+(\d+)\s*[:—-]?\s*(.*?)\s*$"
    )
    matches = list(pattern.finditer(text or ""))
    scenes = []

    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[match.end():end].strip()

        duration_match = re.search(
            r"(?im)^\s*Duration\s*:\s*([\d.]+)",
            body
        )
        # Narration may span multiple lines. Capture it until the next
        # scene field (for example Visual or On-screen text), then normalize
        # whitespace so TTS and subtitle rendering receive complete text.
        narration_match = re.search(
            r"(?ims)^\s*Narration\s*:\s*(.*?)"
            r"(?=^\s*(?:Duration|Visuals?|Shot|Image|B-roll|"
            r"On[- ]screen\s+text|Music|Transition)\s*:|\Z)",
            body,
        )

        duration = float(duration_match.group(1)) if duration_match else 8.0
        duration = max(2.0, min(duration, 120.0))
        narration = (
            re.sub(r"\s+", " ", narration_match.group(1)).strip()
            if narration_match else ""
        )

        scenes.append({
            "number": int(match.group(1)),
            "title": match.group(2).strip() or f"Scene {match.group(1)}",
            "duration": duration,
            "narration": narration,
        })

    return scenes


def _api_request(url, api_key, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "xi-api-key": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST" if payload is not None else "GET",
    )

    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"ElevenLabs returned HTTP {exc.code}: {detail[:1200]}"
        ) from exc
    except Exception as exc:
        raise RuntimeError(f"ElevenLabs connection failed: {exc}") from exc


def get_elevenlabs_voices():
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        raise RuntimeError(
            "ELEVENLABS_API_KEY was not found. Add it to Codespaces Secrets "
            "and restart the Codespace."
        )

    raw = _api_request(f"{ELEVENLABS_BASE}/voices", api_key)
    result = json.loads(raw.decode("utf-8"))
    voices = []

    for voice in result.get("voices", []):
        voice_id = voice.get("voice_id")
        name = voice.get("name")
        if voice_id and name:
            voices.append({
                "id": voice_id,
                "name": name,
                "category": voice.get("category", ""),
            })

    if not voices:
        raise RuntimeError("No voices were returned by your ElevenLabs account.")

    return voices


def generate_elevenlabs_narration(text, voice_id, output_path):
    """Generate narration and save ElevenLabs character-level timing metadata."""
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        raise RuntimeError("ELEVENLABS_API_KEY is missing.")
    if not text.strip():
        raise ValueError("There is no scene narration to generate.")

    url = (
        f"{ELEVENLABS_BASE}/text-to-speech/{voice_id}/with-timestamps"
        "?output_format=mp3_44100_128"
    )
    payload = {
        "text": text[:12000],
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.5,
            "similarity_boost": 0.75,
            "style": 0.0,
            "use_speaker_boost": True,
        },
    }
    raw = _api_request(url, api_key, payload)
    result = json.loads(raw.decode("utf-8"))
    audio_b64 = result.get("audio_base64")
    alignment = result.get("normalized_alignment") or result.get("alignment")
    if not audio_b64 or not alignment:
        raise RuntimeError("ElevenLabs did not return audio with speech timings.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(__import__("base64").b64decode(audio_b64))
    timing_path = output_path.with_suffix(output_path.suffix + ".alignment.json")
    timing_path.write_text(json.dumps({
        "text": text[:12000], "alignment": alignment
    }), encoding="utf-8")
    return output_path


def _build_word_subtitles(narration_path, output_path):
    timing_path = Path(str(narration_path) + ".alignment.json")
    if not timing_path.exists():
        return []
    data = json.loads(timing_path.read_text(encoding="utf-8"))
    alignment = data.get("alignment") or {}
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    if not (len(chars) == len(starts) == len(ends)):
        return []

    aligned_text = "".join(chars)
    words = list(re.finditer(r"\S+", aligned_text))
    groups, current = [], []
    for word in words:
        first, last = word.start(), word.end() - 1
        if last >= len(starts):
            continue
        item = {
            "text": word.group(0),
            "start": float(starts[first]),
            "end": float(ends[last]),
        }
        if current and (len(current) >= 4 or item["start"] - current[0]["start"] > 2.4):
            groups.append(current)
            current = []
        current.append(item)
    if current:
        groups.append(current)

    output = []
    for number, group in enumerate(groups, 1):
        phrase = " ".join(item["text"] for item in group)
        if len(phrase) > 34:
            parts = phrase.split()
            middle = max(1, len(parts) // 2)
            phrase = " ".join(parts[:middle]) + "\n" + " ".join(parts[middle:])
        start = max(0.0, group[0]["start"])
        end = max(start + 0.35, group[-1]["end"] + 0.12)
        output.extend([
            str(number),
            f"{_srt_time(start)} --> {_srt_time(end)}",
            phrase,
            "",
        ])
    Path(output_path).write_text("\n".join(output), encoding="utf-8")
    return output



def _run(command):
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if result.returncode != 0:
        raise RuntimeError(
            (result.stderr or result.stdout or "FFmpeg failed")[-5000:]
        )


def _probe_duration(path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("FFprobe is missing. Install FFmpeg first.")

    result = subprocess.run(
        [
            ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )

    if result.returncode != 0:
        raise RuntimeError("Could not read audio duration.")

    return float(result.stdout.strip())


def _srt_time(seconds):
    ms = int(round(seconds * 1000))
    hours, ms = divmod(ms, 3600000)
    minutes, ms = divmod(ms, 60000)
    secs, ms = divmod(ms, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{ms:03}"


def _escape_filter_path(path):
    value = str(Path(path).resolve())
    value = value.replace("\\", "\\\\")
    value = value.replace(":", "\\:")
    value = value.replace("'", "\\'")
    value = value.replace(",", "\\,")
    value = value.replace("[", "\\[")
    value = value.replace("]", "\\]")
    return value


def _srt_to_ass(srt_path, ass_path, width, height, font_size, position, animation, font_family="DejaVu Sans"):
    """Convert synchronized SRT cues to styled ASS subtitles with optional entrance effects."""
    raw = Path(srt_path).read_text(encoding="utf-8")
    blocks = re.split(r"\n\s*\n", raw.strip())
    alignment = {"Bottom": 2, "Centre": 5, "Top": 8}.get(position, 2)
    margin_v = max(55, int(height * 0.055))
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_family},{int(font_size)},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,0,{alignment},55,55,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for block in blocks:
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        timing = next((line for line in lines if "-->" in line), None)
        if not timing:
            continue
        start_text, end_text = [part.strip() for part in timing.split("-->", 1)]

        def to_ass_time(value):
            hours, minutes, rest = value.replace(",", ".").split(":")
            seconds, fraction = (rest.split(".") + ["0"])[:2]
            centiseconds = int(round(float("0." + fraction) * 100))
            return f"{int(hours)}:{int(minutes):02}:{int(seconds):02}.{centiseconds:02}"

        text_start = lines.index(timing) + 1
        caption = r"\N".join(lines[text_start:]).strip()
        caption = caption.replace("{", r"\{").replace("}", r"\}")
        effect = ""
        x = width // 2
        y = height - margin_v if alignment == 2 else (height // 2 if alignment == 5 else margin_v)
        if animation == "Fade":
            effect = r"{\fad(160,100)}"
        elif animation == "Pop":
            effect = r"{\fscx75\fscy75\t(0,170,\fscx100\fscy100)}"
        elif animation == "Slide up":
            effect = f"{{\\move({x},{y+35},{x},{y},0,220)}}"
        elif animation == "Slide down":
            effect = f"{{\\move({x},{y-35},{x},{y},0,220)}}"
        elif animation == "Slide left":
            effect = f"{{\\move({x+45},{y},{x},{y},0,220)}}"
        elif animation == "Zoom in":
            effect = r"{\fscx60\fscy60\t(0,220,\fscx100\fscy100)}"
        elif animation == "Bounce":
            effect = f"{{\\move({x},{y+18},{x},{y},0,180)\\t(180,360,\\fscy108)\\t(360,520,\\fscy100)}}"
        events.append(
            f"Dialogue: 0,{to_ass_time(start_text)},{to_ass_time(end_text)},"
            f"Default,,0,0,0,,{effect}{caption}"
        )
    Path(ass_path).write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return bool(events)



def _scene_durations_from_alignment(scenes, narration_path, transition, audio_duration):
    """Map each scene to its actual narration timing when ElevenLabs alignment exists.

    Scene narration is matched in order against the word-level alignment. The
    resulting clip lengths include the outgoing crossfade so each next scene
    begins at the start of its own spoken narration.
    """
    if not narration_path:
        return None
    timing_path = Path(str(narration_path) + ".alignment.json")
    if not timing_path.exists():
        return None
    try:
        data = json.loads(timing_path.read_text(encoding="utf-8"))
        alignment = data.get("alignment") or {}
        chars = alignment.get("characters") or []
        starts = alignment.get("character_start_times_seconds") or []
        ends = alignment.get("character_end_times_seconds") or []
        if not chars or not (len(chars) == len(starts) == len(ends)):
            return None

        aligned_text = "".join(chars)
        aligned_words = list(re.finditer(r"\S+", aligned_text))
        if not aligned_words:
            return None

        def clean_token(value):
            return re.sub(r"[^\w']", "", value, flags=re.UNICODE).casefold()

        aligned_tokens = [clean_token(match.group(0)) for match in aligned_words]
        scene_starts = []
        cursor = 0
        for scene in scenes:
            expected = [
                clean_token(token)
                for token in re.findall(r"\S+", scene.get("narration") or "")
            ]
            expected = [token for token in expected if token]
            if not expected:
                return None

            matched = []
            for token in expected:
                found = None
                # Permit a small number of alignment-only token differences
                # (for example punctuation or tokenization around apostrophes).
                for candidate in range(cursor, min(len(aligned_words), cursor + 4)):
                    if aligned_tokens[candidate] == token:
                        found = candidate
                        break
                if found is None:
                    return None
                matched.append(found)
                cursor = found + 1

            first_match = aligned_words[matched[0]]
            scene_starts.append(max(0.0, float(starts[first_match.start()])))

        if not scene_starts or any(
            scene_starts[i] <= scene_starts[i - 1]
            for i in range(1, len(scene_starts))
        ):
            return None

        scene_starts[0] = 0.0
        durations = []
        for index, start in enumerate(scene_starts):
            if index < len(scene_starts) - 1:
                duration = scene_starts[index + 1] - start + transition
            else:
                duration = audio_duration - start
            if duration <= 0.25:
                return None
            durations.append(duration)

        # The timeline's crossfades subtract one transition per scene boundary,
        # so these clip lengths finish at the exact narration duration.
        return durations
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None



def generate_thumbnail(image_path, output_path, title, subtitle="Dermatology education"):
    """Create a clean social thumbnail from a selected scene image using FFmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required to create a thumbnail.")
    def esc(value):
        return (str(value).replace("\\", r"\\").replace(":", r"\\:")
                .replace("'", r"\\'").replace(",", r"\\,")
                .replace("%", r"\\%").replace("[", r"\\[")
                .replace("]", r"\\]"))
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    safe_title = esc((title or "Dermatology").strip()[:70])
    safe_subtitle = esc((subtitle or "").strip()[:90])
    vf = (
        "scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,drawbox=x=0:y=1250:w=1080:h=670:color=black@0.58:t=fill,"
        f"drawtext=text='{safe_title}':fontcolor=white:fontsize=64:"
        "line_spacing=12:x=70:y=1390:"
        "shadowcolor=black:shadowx=2:shadowy=2,"
        f"drawtext=text='{safe_subtitle}':fontcolor=white:fontsize=34:"
        "x=72:y=1650:shadowcolor=black:shadowx=2:shadowy=2"
    )
    _run([ffmpeg, "-y", "-i", str(Path(image_path).resolve()),
          "-vf", vf, "-frames:v", "1", "-q:v", "2", str(output_path)])
    return output_path


def inspect_render(output_path, expected_ratio=None, subtitle_path=None):
    """Return a non-clinical technical quality report for a rendered MP4."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("FFprobe is missing. Install FFmpeg first.")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format",
         "-of", "json", str(output_path)],
        capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError("Could not inspect the rendered video.")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    width, height = int(video.get("width", 0)), int(video.get("height", 0))
    duration = float(fmt.get("duration") or 0)
    report = {
        "duration_seconds": round(duration, 2),
        "resolution": f"{width} × {height}" if width and height else "Unknown",
        "video_codec": video.get("codec_name", "Unknown"),
        "audio_present": bool(audio),
        "audio_codec": audio.get("codec_name", "None") if audio else "None",
        "file_size_mb": round(Path(output_path).stat().st_size / (1024 * 1024), 2),
        "subtitles_file": bool(subtitle_path and Path(subtitle_path).exists()
                               and Path(subtitle_path).stat().st_size > 0),
    }
    expected = {"9:16": (1080,1920), "16:9": (1920,1080), "1:1": (1080,1080)}
    checks = [
        ("Video stream detected", bool(video)),
        ("Resolution matches selected format",
         not expected_ratio or (width, height) == expected.get(expected_ratio)),
        ("Audio track present", bool(audio)),
        ("Video duration is greater than zero", duration > 0),
        ("Subtitle file created", report["subtitles_file"]),
    ]
    report["checks"] = checks
    report["passed"] = all(ok for _, ok in checks)
    return report


def render_video(
    scenes,
    image_paths,
    output_path,
    ratio,
    narration_path=None,
    music_path=None,
    transition_duration=0.6,
    subtitle_font_size=22,
    subtitle_position="Bottom",
    subtitle_animation="Fade",
    subtitle_font_family="DejaVu Sans",
    motion_style="Gentle zoom",
    scene_motion_styles=None,
    transition_style="Fade",
    voice_volume=1.0,
    music_volume=0.12,
    audio_fade=0.8,
):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed.")

    if not scenes or len(scenes) != len(image_paths):
        raise ValueError("Every scene must have a selected image.")

    sizes = {
        "9:16": (1080, 1920),
        "16:9": (1920, 1080),
        "1:1": (1080, 1080),
    }
    if ratio not in sizes:
        raise ValueError("Unsupported video format.")

    width, height = sizes[ratio]
    fps = 30
    transition_duration = max(0.05, min(float(transition_duration), 1.5))
    transition_styles = {
        "Fade": "fade", "Dissolve": "dissolve", "Wipe left": "wipeleft",
        "Slide left": "slideleft", "Circle open": "circleopen",
    }
    xfade_style = transition_styles.get(transition_style, "fade")
    voice_volume = max(0.0, min(float(voice_volume), 2.0))
    music_volume = max(0.0, min(float(music_volume), 1.0))
    audio_fade = max(0.05, min(float(audio_fade), 5.0))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    for path in image_paths:
        if not Path(path).is_file():
            raise FileNotFoundError(f"Scene image not found: {path}")

    if narration_path and not Path(narration_path).is_file():
        raise FileNotFoundError("Narration audio file was not found.")
    if music_path and not Path(music_path).is_file():
        raise FileNotFoundError("Music audio file was not found.")

    base_durations = [max(2.0, float(s.get("duration", 8.0))) for s in scenes]
    transition = transition_duration if len(scenes) > 1 else 0.0

    if narration_path:
        audio_duration = _probe_duration(narration_path)
        # Prefer true scene-by-scene ElevenLabs word timings. If the narration
        # was uploaded or alignment cannot be matched safely, retain the
        # duration-weighted fallback so rendering remains reliable.
        durations = _scene_durations_from_alignment(
            scenes, narration_path, transition, audio_duration
        )
        if durations is None:
            desired_scene_sum = audio_duration + transition * (len(scenes) - 1)
            factor = desired_scene_sum / sum(base_durations)
            durations = [d * factor for d in base_durations]
    else:
        durations = base_durations

    # Use exact ElevenLabs character timings when available.
    subtitle_path = output_path.with_suffix(".srt")
    subtitle_lines = (
        _build_word_subtitles(narration_path, subtitle_path)
        if narration_path else []
    )
    if not subtitle_lines:
        # Fallback for uploaded audio: estimated scene-level captions.
        cursor = 0.0
        subtitle_number = 1
        for index, scene in enumerate(scenes):
            narration = (scene.get("narration") or "").strip()
            scene_start = max(0.0, cursor)
            scene_end = scene_start + durations[index]
            if narration:
                subtitle_lines.extend([
                    str(subtitle_number),
                    f"{_srt_time(scene_start)} --> {_srt_time(scene_end)}",
                    narration,
                    "",
                ])
                subtitle_number += 1
            cursor += durations[index] - (
                transition if index < len(scenes) - 1 else 0.0
            )
        subtitle_path.write_text("\n".join(subtitle_lines), encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="dermastudio_portrait_") as tmp:
        tmp = Path(tmp)
        segments = []

        # Render every image as a full-resolution animated video segment.
        for index, (image_path, duration) in enumerate(zip(image_paths, durations)):
            segment = tmp / f"scene_{index:03}.mp4"
            frames = max(2, int(round(duration * fps)))
            safe_duration = frames / fps

            # Preserve the complete source image as the foreground.
            # Oversized foreground scaling can crop important anatomy and context.
            # A softly blurred background fills the remaining canvas for every ratio.
            bg_width = width * 2
            bg_height = height * 2
            fg_width = int(width * 0.94)
            fg_height = int(height * 0.94)

            direction = 1 if index % 2 == 0 else -1

            motion_presets = {
                "Gentle zoom": ("min(zoom+0.0011,1.16)", 0.010, 0.008),
                "Dynamic zoom": ("min(zoom+0.0022,1.24)", 0.018, 0.014),
                "Slow pan": ("1.10", 0.020, 0.014),
                "Static": ("1.0", 0.0, 0.0),
            }
            selected_motion = (
                scene_motion_styles[index]
                if scene_motion_styles and index < len(scene_motion_styles)
                else motion_style
            )
            zoom, pan_x, pan_y = motion_presets.get(
                selected_motion, motion_presets.get(
                    motion_style, motion_presets["Gentle zoom"]
                )
            )
            x_position = (
                f"iw/2-(iw/zoom/2)+sin(on/65)*iw*{pan_x}*{direction}"
            )
            y_position = (
                f"ih/2-(ih/zoom/2)+cos(on/80)*ih*{pan_y}"
            )

            segment_filter = (
                "[0:v]split=2[bg][fg];"
                f"[bg]scale={bg_width}:{bg_height}:"
                "force_original_aspect_ratio=increase,"
                f"crop={bg_width}:{bg_height},"
                "boxblur=40:2,eq=brightness=-0.18[bg2];"
                f"[fg]scale={fg_width}:{fg_height}:"
                "force_original_aspect_ratio=decrease,"
                "eq=contrast=1.025:saturation=1.045:brightness=0.003,"
                "unsharp=5:5:0.35:3:3:0.0[fg2];"
                "[bg2][fg2]overlay=(W-w)/2:(H-h)/2,"
                "zoompan="
                f"z='{zoom}':"
                f"x='{x_position}':"
                f"y='{y_position}':"
                f"d=1:s={width}x{height}:fps={fps},"
                "setsar=1,format=yuv420p[outv]"
            )

            _run([
                ffmpeg, "-y",
                "-loop", "1",
                "-i", str(Path(image_path).resolve()),
                "-filter_complex", segment_filter,
                "-map", "[outv]",
                "-frames:v", str(frames),
                "-an",
                "-c:v", "libx264",
                "-preset", "medium",
                "-crf", "18",
                "-pix_fmt", "yuv420p",
                "-r", str(fps),
                str(segment),
            ])

            segments.append(segment)

        # Build the final video with normalized clips and crossfades.
        command = [ffmpeg, "-y"]

        for segment in segments:
            command.extend(["-i", str(segment)])

        audio_inputs = []
        next_input = len(segments)

        if narration_path:
            command.extend(["-i", str(Path(narration_path).resolve())])
            audio_inputs.append((next_input, "voice"))
            next_input += 1

        if music_path:
            command.extend(["-stream_loop", "-1", "-i", str(Path(music_path).resolve())])
            audio_inputs.append((next_input, "music"))

        filters = []

        for i in range(len(segments)):
            filters.append(
                f"[{i}:v]fps={fps},settb=AVTB,"
                f"format=yuv420p[v{i}]"
            )

        previous = "[v0]"

        for i in range(1, len(segments)):
            offset = sum(durations[:i]) - transition * i
            current = f"[xf{i}]"

            filters.append(
                f"{previous}[v{i}]"
                f"xfade=transition={xfade_style}:"
                f"duration={transition:.3f}:"
                f"offset={offset:.3f}{current}"
            )
            previous = current

        # Burn styled ASS subtitles into the MP4; cue timings remain unchanged.
        if subtitle_lines:
            ass_path = output_path.with_suffix(".ass")
            _srt_to_ass(
                subtitle_path,
                ass_path,
                width,
                height,
                subtitle_font_size,
                subtitle_position,
                subtitle_animation,
                subtitle_font_family,
            )
            subtitle_file = _escape_filter_path(ass_path)
            filters.append(
                f"{previous}subtitles=filename='{subtitle_file}'[vout]"
            )
        else:
            filters.append(f"{previous}null[vout]")

        if narration_path and music_path:
            voice_index = audio_inputs[0][0]
            music_index = audio_inputs[1][0]

            filters.append(
                f"[{voice_index}:a]"
                "aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume={voice_volume:.3f},afade=t=in:st=0:d={audio_fade:.2f}[voice];"
                f"[{music_index}:a]"
                "aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume={music_volume:.3f},afade=t=in:st=0:d={audio_fade:.2f}[music];"
                "[voice][music]amix=inputs=2:duration=first:"
                f"dropout_transition=2,afade=t=out:st={max(0.0, audio_duration-audio_fade):.3f}:d={audio_fade:.2f},"
                "alimiter=limit=0.95[aout]"
            )
        elif narration_path:
            voice_index = audio_inputs[0][0]
            filters.append(
                f"[{voice_index}:a]"
                "aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume={voice_volume:.3f},afade=t=in:st=0:d={audio_fade:.2f},"
                f"afade=t=out:st={max(0.0, _probe_duration(narration_path)-audio_fade):.3f}:d={audio_fade:.2f},"
                "alimiter=limit=0.95[aout]"
            )
        elif music_path:
            music_index = audio_inputs[0][0]
            filters.append(
                f"[{music_index}:a]"
                "aformat=sample_rates=44100:channel_layouts=stereo,"
                f"volume={music_volume:.3f},afade=t=in:st=0:d={audio_fade:.2f},"
                "alimiter=limit=0.95[aout]"
            )

        command.extend(["-filter_complex", ";".join(filters)])
        command.extend(["-map", "[vout]"])

        if audio_inputs:
            command.extend(["-map", "[aout]"])
        else:
            command.append("-an")

        total_duration = sum(durations) - transition * (len(segments) - 1)

        command.extend([
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-r", str(fps),
        ])

        if audio_inputs:
            command.extend(["-c:a", "aac", "-b:a", "192k", "-shortest"])

        command.extend([
            "-t", f"{total_duration:.3f}",
            "-movflags", "+faststart",
            str(output_path),
        ])

        _run(command)

    return output_path
