import streamlit as st
import sqlite3
import os
import html
import io
import zipfile
import json
import base64
import urllib.request
import urllib.error
import urllib.parse
import shutil
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

# ============================================================
# DERMASTUDIO — COMPLETE WORKSPACE
# Existing projects and visual assets are preserved by migration.
# ============================================================

st.set_page_config(
    page_title="DermaStudio",
    page_icon="🧴",
    layout="wide",
    initial_sidebar_state="collapsed",
)

DB_NAME = "dermastudio.db"
ASSET_DIR = Path("dermastudio_assets")
ASSET_DIR.mkdir(parents=True, exist_ok=True)

MODEL_ID = "@cf/black-forest-labs/flux-1-schnell"
CLOUDFLARE_ENDPOINT = (
    "https://api.cloudflare.com/client/v4/accounts/"
    "{account_id}/ai/run/" + MODEL_ID
)


# ----------------------------- DATABASE -----------------------------

def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_database():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                language TEXT,
                duration INTEGER,
                platform TEXT,
                style TEXT,
                audience TEXT,
                created TEXT,
                prompt TEXT DEFAULT '',
                script TEXT DEFAULT '',
                scenes TEXT DEFAULT '',
                approved INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS visual_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER,
                filename TEXT NOT NULL,
                prompt TEXT,
                visual_style TEXT,
                created TEXT,
                source TEXT DEFAULT 'Cloudflare',
                FOREIGN KEY(project_id) REFERENCES projects(id)
            )
        """)
        # Non-destructive migration for databases created by older app versions.
        # Add any missing project fields in place; never drop or recreate user data.
        project_columns = {
            row["name"] for row in
            conn.execute("PRAGMA table_info(projects)").fetchall()
        }
        required_project_columns = {
            "topic": "TEXT NOT NULL DEFAULT ''",
            "language": "TEXT",
            "duration": "INTEGER",
            "platform": "TEXT",
            "style": "TEXT",
            "audience": "TEXT",
            "created": "TEXT",
            "prompt": "TEXT DEFAULT ''",
            "script": "TEXT DEFAULT ''",
            "scenes": "TEXT DEFAULT ''",
            "approved": "INTEGER DEFAULT 0",
        }
        for column_name, column_type in required_project_columns.items():
            if column_name not in project_columns:
                conn.execute(
                    f"ALTER TABLE projects ADD COLUMN {column_name} {column_type}"
                )

        # Safe migration: add title to old databases without deleting anything.
        columns = {
            row["name"] for row in
            conn.execute("PRAGMA table_info(visual_assets)").fetchall()
        }
        if "title" not in columns:
            conn.execute(
                "ALTER TABLE visual_assets ADD COLUMN title TEXT DEFAULT ''"
            )
        conn.execute("""
            UPDATE visual_assets
            SET title = CASE
                WHEN title IS NULL OR TRIM(title) = ''
                THEN 'Visual ' || id
                ELSE title
            END
        """)


def load_projects():
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM projects ORDER BY id DESC"
        ).fetchall()]


def save_project(data):
    with get_connection() as conn:
        # Older databases may have a NOT NULL created_at column, while newer
        # databases use created. Populate whichever timestamp columns exist.
        columns = {
            row["name"] for row in
            conn.execute("PRAGMA table_info(projects)").fetchall()
        }
        now = datetime.now()
        values_by_column = {
            "topic": data["topic"],
            "language": data["language"],
            "duration": data["duration"],
            "platform": data["platform"],
            "style": data["style"],
            "audience": data["audience"],
            "created": now.strftime("%d %b %Y, %I:%M %p"),
            "created_at": now.isoformat(timespec="seconds"),
            "updated_at": now.isoformat(timespec="seconds"),
            "data": json.dumps(data, ensure_ascii=False),
        }
        insert_columns = [
            name for name in values_by_column if name in columns
        ]
        placeholders = ", ".join("?" for _ in insert_columns)
        column_sql = ", ".join(insert_columns)
        values = [values_by_column[name] for name in insert_columns]
        cur = conn.execute(
            f"INSERT INTO projects ({column_sql}) VALUES ({placeholders})",
            values,
        )
        return cur.lastrowid


def update_project(project_id, prompt, script, scenes, approved):
    with get_connection() as conn:
        conn.execute("""
            UPDATE projects
            SET prompt=?, script=?, scenes=?, approved=?
            WHERE id=?
        """, (prompt, script, scenes, int(approved), project_id))


def get_project(project_id):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id=?", (project_id,)
        ).fetchone()
        return dict(row) if row else None


def delete_project(project_id):
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT filename FROM visual_assets WHERE project_id=?",
            (project_id,),
        ).fetchall()
        conn.execute("DELETE FROM visual_assets WHERE project_id=?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
    for row in rows:
        try:
            Path(row["filename"]).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        shutil.rmtree(ASSET_DIR / str(project_id), ignore_errors=True)
    except OSError:
        pass


def load_assets(project_id=None, search_text=""):
    with get_connection() as conn:
        sql = """
            SELECT visual_assets.*, projects.topic AS project_topic
            FROM visual_assets
            LEFT JOIN projects ON projects.id = visual_assets.project_id
        """
        conditions, values = [], []
        if project_id is not None:
            conditions.append("visual_assets.project_id=?")
            values.append(project_id)
        if search_text.strip():
            term = f"%{search_text.strip()}%"
            conditions.append(
                "(visual_assets.title LIKE ? OR visual_assets.prompt LIKE ? "
                "OR projects.topic LIKE ?)"
            )
            values.extend([term, term, term])
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY visual_assets.id DESC"
        return [dict(row) for row in conn.execute(sql, values).fetchall()]


def save_asset(project_id, image_bytes, prompt, visual_style,
               source="Gemini", title=None, extension=".png"):
    folder = ASSET_DIR / str(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    extension = extension.lower()
    if extension not in [".png", ".jpg", ".jpeg", ".webp"]:
        extension = ".png"
    filename = folder / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}{extension}"
    filename.write_bytes(image_bytes)
    asset_title = (title or "").strip() or f"{source} visual"
    with get_connection() as conn:
        cur = conn.execute("""
            INSERT INTO visual_assets
            (project_id, filename, prompt, visual_style, created, source, title)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            project_id, str(filename), prompt, visual_style,
            datetime.now().strftime("%d %b %Y, %I:%M %p"),
            source, asset_title,
        ))
        return cur.lastrowid


def rename_asset(asset_id, new_title):
    with get_connection() as conn:
        conn.execute(
            "UPDATE visual_assets SET title=? WHERE id=?",
            (new_title.strip(), asset_id),
        )


def delete_asset(asset_id):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT filename FROM visual_assets WHERE id=?", (asset_id,)
        ).fetchone()
        conn.execute("DELETE FROM visual_assets WHERE id=?", (asset_id,))
    if row:
        try:
            Path(row["filename"]).unlink(missing_ok=True)
        except OSError:
            pass


def reuse_asset(asset_id, destination_project_id):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM visual_assets WHERE id=?", (asset_id,)
        ).fetchone()
    if not row:
        raise ValueError("The selected asset could not be found.")
    source_path = Path(row["filename"])
    if not source_path.exists():
        raise FileNotFoundError("The original image file is missing.")
    return save_asset(
        destination_project_id,
        source_path.read_bytes(),
        row["prompt"] or "",
        row["visual_style"] or "Reused",
        source="Reused",
        title=row["title"] or "Reused visual",
        extension=source_path.suffix,
    )


def parse_scene_blocks(scene_text, narration=""):
    """Extract numbered scenes from a saved scene plan."""
    text = (scene_text or "").strip()
    if not text:
        text = (narration or "").strip()
    if not text:
        return []

    pattern = re.compile(
        r"(?im)^\s*Scene\s+(\d+)\s*[:—-]?\s*(.*?)\s*$"
    )
    matches = list(pattern.finditer(text))
    scenes = []

    if matches:
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            scenes.append({
                "number": int(match.group(1)),
                "title": match.group(2).strip() or f"Scene {match.group(1)}",
                "body": text[match.end():end].strip(),
            })
    else:
        blocks = [
            item.strip()
            for item in re.split(r"\n\s*\n", text)
            if item.strip()
        ]
        scenes = [
            {"number": i + 1, "title": f"Scene {i + 1}", "body": item}
            for i, item in enumerate(blocks)
        ]

    return scenes



def inspect_source_image(path, ratio):
    """Check that a selected scene image is readable and suitable for the output canvas."""
    from PIL import Image

    canvas_sizes = {
        "9:16": (1080, 1920),
        "16:9": (1920, 1080),
        "1:1": (1080, 1080),
    }
    image_path = Path(path)
    if not image_path.is_file():
        return {"ok": False, "message": "File is missing.", "dimensions": "Unavailable"}

    try:
        with Image.open(image_path) as image:
            image.verify()
        with Image.open(image_path) as image:
            image_width, image_height = image.size
            image_format = image.format or image_path.suffix.lstrip(".").upper()
    except Exception as exc:
        return {
            "ok": False,
            "message": f"Image cannot be decoded ({type(exc).__name__}).",
            "dimensions": "Unreadable",
        }

    canvas_width, canvas_height = canvas_sizes.get(ratio, (1080, 1920))
    scale = min(canvas_width / image_width, canvas_height / image_height)
    fit_width = int(round(image_width * scale))
    fit_height = int(round(image_height * scale))
    megapixels = (image_width * image_height) / 1_000_000
    warnings = []
    if megapixels < 0.75 or min(fit_width, fit_height) < 720:
        warnings.append("Low resolution; may look soft in the final video.")
    if image_width < 640 or image_height < 640:
        warnings.append("Small source dimensions; consider a higher-resolution image.")

    return {
        "ok": True,
        "message": " ".join(warnings) if warnings else "Readable; resolution looks suitable.",
        "dimensions": f"{image_width} × {image_height} ({image_format})",
        "fit": f"{fit_width} × {fit_height}",
        "warning": bool(warnings),
    }


def recommend_scene_motion(scene):
    """Choose a free FFmpeg motion treatment from scene wording."""
    text = " ".join([
        str(scene.get("title") or ""),
        str(scene.get("narration") or ""),
        str(scene.get("body") or ""),
    ]).casefold()
    if any(word in text for word in (
        "anatomy", "epiderm", "dermis", "hypoderm", "follicle",
        "barrier", "histology", "cross-section", "layers",
    )):
        return "Slow pan"
    if any(word in text for word in (
        "mechanism", "pathway", "process", "cycle", "how it works",
        "formation", "production", "sequence",
    )):
        return "Dynamic zoom"
    if any(word in text for word in (
        "routine", "application", "apply", "treatment", "product",
        "steps", "morning", "evening",
    )):
        return "Slow pan"
    if any(word in text for word in (
        "intro", "introduction", "overview", "summary", "conclusion",
        "takeaway", "myth", "fact",
    )):
        return "Dynamic zoom"
    return "Gentle zoom"


def recommend_visual_type(scene):
    """Suggest a visual approach from scene wording without adding clinical claims."""
    text = " ".join([
        str(scene.get("title") or ""),
        str(scene.get("narration") or ""),
        str(scene.get("body") or ""),
    ]).casefold()
    rules = [
        (("epiderm", "dermis", "hypoderm", "skin layer", "follicle", "sebaceous", "barrier", "anatomy", "cross-section"), "3D skin anatomy illustration"),
        (("histology", "microscopy", "biopsy", "melanocyte", "keratinocyte", "cellular"), "Microscopic / histology-style illustration"),
        (("pathway", "mechanism", "inflammation", "immune", "cycle", "process", "formation", "production"), "Mechanism / pathway diagram"),
        (("acne", "psoriasis", "eczema", "vitiligo", "melasma", "rosacea", "lesion", "rash", "condition"), "Clinical condition educational visual"),
        (("routine", "apply", "application", "cleanser", "moisturizer", "sunscreen", "skincare", "product"), "Skincare routine / product scene"),
        (("patient", "consultation", "doctor", "clinic", "lifestyle", "sun protection"), "Lifestyle / clinic B-roll"),
        (("summary", "conclusion", "takeaway", "myth", "fact", "intro", "overview"), "Minimal editorial concept visual"),
    ]
    for keywords, category in rules:
        if any(word in text for word in keywords):
            return category
    return "3D medical illustration"


def make_scene_image_prompt(project, scene, style_profile=None, visual_type=None):
    body = str(scene.get("body") or "").strip()
    visual = re.search(
        r"(?im)^\s*(?:visuals?|shot|image|b-roll)\s*:\s*(.+)$",
        body
    )
    direction = visual.group(1).strip() if visual else body
    profile = style_profile or {}
    visual_type = visual_type or recommend_visual_type(scene)

    return (
        "Create one frame for a cohesive professional dermatology education video. "
        "Educational illustration only; not clinical evidence or a diagnostic image. "
        f"Topic: {project.get('topic', 'Dermatology education')}. "
        f"Scene: {scene.get('title', 'Scene')}. "
        f"Visual approach: {visual_type}. "
        f"Art direction: {profile.get('style', 'Premium 3D medical illustration')}. "
        f"Colour palette: {profile.get('palette', 'Warm ivory, deep navy and muted teal')}. "
        f"Background: {profile.get('background', 'Clean soft neutral studio background')}. "
        "Maintain the same visual identity, palette, lighting, contrast and level "
        "of detail across every scene in this project. "
        f"Visual direction from the script: {direction[:1000]}. "
        "Use plausible anatomy and only depict details supported by the script. "
        "Do not invent clinical findings, lesions, labels or text. "
        "No logos, watermarks, identifiable real patients or graphic injury."
    )



init_database()


# ----------------------------- IMAGE PROVIDERS -----------------------------

GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image").strip()
GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


def gemini_ready():
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def generate_gemini_image(prompt, width, height, steps=4):
    """Generate a high-quality image with Google's Gemini image model.

    Uses the Gemini Interactions API and returns the first generated image.
    Width/height are converted to a supported aspect ratio; the model controls
    the actual output resolution.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "Gemini API key is missing. Add GEMINI_API_KEY to GitHub Codespaces "
            "Secrets, then restart the Codespace."
        )

    ratios = [(9 / 16, "9:16"), (16 / 9, "16:9"), (1.0, "1:1")]
    target = float(width) / max(1, float(height))
    aspect_ratio = min(ratios, key=lambda item: abs(item[0] - target))[1]
    payload = {
        "model": GEMINI_IMAGE_MODEL,
        "input": [
            {
                "type": "text",
                "text": (
                    "Create one polished, publication-quality visual for a "
                    "professional dermatology education video. Follow the visual "
                    "direction precisely. Prioritise coherent composition, "
                    "realistic lighting, anatomically plausible skin structures, "
                    "clear subject hierarchy and fine detail. This is an "
                    "educational illustration, not a real patient photograph "
                    "or diagnostic evidence. Do not add text, labels, captions, "
                    "logos, watermarks, UI elements, or decorative borders. "
                    "Do not invent clinical findings.\n\n"
                    + str(prompt).strip()[:7000]
                ),
            }
        ],
        "response_format": {
            "type": "image",
            "aspect_ratio": aspect_ratio,
            "image_size": "2K",
        },
    }
    request = urllib.request.Request(
        GEMINI_INTERACTIONS_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            data = json.loads(response.read().decode("utf-8"))
        # The Interactions API exposes output_image in some SDK responses and
        # model-output image parts in the REST response.
        output_image = data.get("output_image") or {}
        image_b64 = output_image.get("data") if isinstance(output_image, dict) else None
        mime_type = output_image.get("mime_type", "image/png") if isinstance(output_image, dict) else "image/png"
        if not image_b64:
            for step in data.get("steps", []):
                for part in step.get("content", []) or []:
                    if part.get("type") == "image" and part.get("data"):
                        image_b64 = part["data"]
                        mime_type = part.get("mime_type", "image/png")
                        break
                if image_b64:
                    break
        if not image_b64:
            detail = data.get("error") or data.get("status") or "No image was returned."
            raise RuntimeError(f"Gemini did not return an image: {detail}")
        image_bytes = base64.b64decode(image_b64)
        if not image_bytes.startswith(b"\x89PNG") and not image_bytes.startswith(b"\xff\xd8"):
            raise RuntimeError(f"Gemini returned an unsupported image format ({mime_type}).")
        # Normalize JPEG responses to PNG because generated visuals are
        # stored and exported with a .png extension throughout the workspace.
        if image_bytes.startswith(b"\\xff\\xd8"):
            try:
                from PIL import Image
                converted = io.BytesIO()
                with Image.open(io.BytesIO(image_bytes)) as image:
                    image.convert("RGB").save(converted, format="PNG")
                image_bytes = converted.getvalue()
            except Exception as exc:
                raise RuntimeError(
                    f"Gemini returned a JPEG image that could not be normalized to PNG: {exc}"
                ) from exc
        return image_bytes
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini API error {exc.code}: {detail[:1200]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not connect to Gemini: {exc.reason}") from exc


def search_openverse_images(query, limit=8):
    """Search openly licensed images suitable for commercial reuse."""
    params = urllib.parse.urlencode({
        "q": str(query).strip()[:180],
        "page_size": max(1, min(int(limit), 12)),
        "license_type": "commercial",
        "mature": "false",
        "filter_dead": "true",
    })
    request = urllib.request.Request(
        "https://api.openverse.org/v1/images/?" + params,
        headers={"User-Agent": "DermaStudio/1.0 (educational video workspace)"},
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = json.loads(response.read().decode("utf-8"))
        results = []
        for item in payload.get("results", []):
            image_url = item.get("url")
            if not image_url or not image_url.startswith("https://"):
                continue
            results.append({
                "id": item.get("id", ""),
                "title": item.get("title") or "Untitled image",
                "creator": item.get("creator") or "Creator not listed",
                "creator_url": item.get("creator_url") or "",
                "license": (item.get("license") or "unknown").upper(),
                "license_version": item.get("license_version") or "",
                "license_url": item.get("license_url") or "",
                "source_url": item.get("foreign_landing_url") or "",
                "image_url": image_url,
                "thumbnail": item.get("thumbnail") or image_url,
                "provider": item.get("provider") or item.get("source") or "Openverse",
                "filetype": (item.get("filetype") or "jpg").lower(),
                "attribution": item.get("attribution") or "",
            })
        return results
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Openverse search error {exc.code}: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not reach Openverse: {exc.reason}") from exc


def download_openverse_image(item):
    """Download a selected result with size and file-signature checks."""
    request = urllib.request.Request(
        item["image_url"],
        headers={"User-Agent": "DermaStudio/1.0"},
    )
    with urllib.request.urlopen(request, timeout=40) as response:
        content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
        data = response.read(15 * 1024 * 1024 + 1)
    if len(data) > 15 * 1024 * 1024:
        raise ValueError("Image is larger than the 15 MB import limit.")
    if data.startswith(b"\x89PNG"):
        extension = ".png"
    elif data.startswith(b"\xff\xd8"):
        extension = ".jpg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        extension = ".webp"
    else:
        raise ValueError(f"Unsupported image file returned ({content_type or 'unknown type'}).")
    return data, extension


# Existing Cloudflare-generated assets remain available; new visuals can use Gemini
# when the API project has image quota, or Openverse's openly licensed image library.


# ----------------------------- SESSION / HELPERS -----------------------------

if "navigation" not in st.session_state:
    st.session_state.navigation = "Dashboard"
if "current_project_id" not in st.session_state:
    st.session_state.current_project_id = None
if "script_editor_project_id" not in st.session_state:
    st.session_state.script_editor_project_id = None

def project_labels(projects):
    return {f"{p['topic']} (Project #{p['id']})": p for p in projects}

def select_project(projects, key, default_id=None):
    mapping = project_labels(projects)
    labels = list(mapping.keys())
    default_label = next(
        (label for label, project in mapping.items()
         if project["id"] == default_id),
        labels[0],
    )
    selected = st.selectbox(
        "Select project", labels, index=labels.index(default_label), key=key
    )
    return mapping[selected]


# ----------------------------- DESIGN -----------------------------

st.markdown("""
<style>
.stApp { background: #f7f8fc; color: #24233a; }
header[data-testid="stHeader"] { background: #f7f8fc; }
.block-container { padding-top: 1.3rem; max-width: 1320px; }
.hero {
    background: linear-gradient(120deg,#fff,#f0edff);
    border: 1px solid #e7e2ff; border-radius: 18px;
    padding: 26px; margin-bottom: 18px;
}
.metric {
    background: white; border: 1px solid #e9eaf1;
    border-radius: 14px; padding: 16px;
}
div.stButton > button {
    border-radius: 10px; min-height: 40px; font-weight: 600;
}
</style>
""", unsafe_allow_html=True)

left, right = st.columns([1, 2])
with left:
    st.markdown("## 🧴 DermaStudio")
with right:
    st.markdown(
        "<p style='text-align:right;color:#85859a;padding-top:12px;'>"
        "Your dermatology content workspace</p>",
        unsafe_allow_html=True,
    )
st.divider()

pages = [
    "Dashboard", "Create Video", "Script Studio", "Voice Studio",
    "Visual Studio", "Video Editor", "Publishing Kit", "My Projects",
]
# The radio widget is the source of truth for user taps. Buttons request
# a destination through navigation_request, which is applied before the
# radio widget is created on the next rerun.
if "navigation_request" not in st.session_state:
    st.session_state.navigation_request = None
if "navigation_radio" not in st.session_state:
    st.session_state.navigation_radio = st.session_state.navigation
if st.session_state.navigation_request is not None:
    st.session_state.navigation_radio = st.session_state.navigation_request
    st.session_state.navigation = st.session_state.navigation_request
    st.session_state.navigation_request = None

selected_page = st.radio(
    "Navigation", pages, horizontal=True,
    label_visibility="collapsed", key="navigation_radio",
)
st.session_state.navigation = selected_page
projects = load_projects()


# ----------------------------- DASHBOARD -----------------------------

if selected_page == "Dashboard":
    assets = load_assets()
    st.markdown("""
    <div class="hero">
      <h1>Welcome to DermaStudio ✨</h1>
      <p>Plan, write and produce educational dermatology content.</p>
    </div>
    """, unsafe_allow_html=True)
    c1, c2, c3 = st.columns(3)
    for col, label, value in [
        (c1, "Projects", len(projects)),
        (c2, "Saved visuals", len(assets)),
        (c3, "Workspace", "Ready"),
    ]:
        with col:
            st.markdown(
                f"<div class='metric'><div>{label}</div>"
                f"<h2>{value}</h2></div>",
                unsafe_allow_html=True,
            )
    st.subheader("Start creating")
    if st.button("＋ Create a new video", use_container_width=True):
        st.session_state.navigation_request = "Create Video"
        st.rerun()
    st.subheader("Production workflow")
    st.caption(
        "Track each project from its script through visuals, review and final render. "
        "Progress is calculated from your saved project files and review status."
    )
    if projects:
        for p in projects[:8]:
            project_assets = load_assets(p["id"])
            script_ready = bool((p.get("script") or "").strip())
            scenes_ready = bool((p.get("scenes") or "").strip())
            visuals_ready = any(
                Path(asset.get("filename") or "").exists()
                and Path(asset.get("filename") or "").suffix.lower()
                in [".png", ".jpg", ".jpeg", ".webp"]
                for asset in project_assets
            )
            reviewed = bool(p.get("approved"))
            render_files = list(Path("dermastudio_renders").glob(
                f"project_{p['id']}_*_phase7.mp4"
            )) if Path("dermastudio_renders").exists() else []
            rendered = any(file.is_file() and file.stat().st_size > 0 for file in render_files)
            steps = [
                ("Narration script saved", script_ready),
                ("Scene plan saved", scenes_ready),
                ("Visual assets ready", visuals_ready),
                ("Clinical review marked complete", reviewed),
                ("Final video rendered", rendered),
            ]
            completed = sum(1 for _, done in steps if done)
            progress = completed / len(steps)
            with st.expander(
                f"{p['topic']} · {completed}/{len(steps)} stages complete",
                expanded=(p["id"] == st.session_state.current_project_id),
            ):
                st.progress(progress, text=f"{round(progress * 100)}% complete")
                for label, done in steps:
                    st.write(("✓ " if done else "○ ") + label)
                st.caption(
                    f"{p.get('platform') or 'Platform not set'} · "
                    f"Created {p.get('created') or 'date unavailable'} · "
                    f"{len(project_assets)} saved visual(s)"
                )
                next_page = (
                    "Script Studio" if not script_ready or not scenes_ready
                    else "Visual Studio" if not visuals_ready
                    else "Script Studio" if not reviewed
                    else "Video Editor" if not rendered
                    else "Publishing Kit"
                )
                if st.button(
                    f"Continue in {next_page}",
                    key=f"dashboard_continue_{p['id']}",
                    use_container_width=True,
                ):
                    st.session_state.current_project_id = p["id"]
                    st.session_state.navigation_request = next_page
                    st.rerun()
    else:
        st.info("No projects yet. Create your first video project.")


# ----------------------------- CREATE VIDEO -----------------------------

elif selected_page == "Create Video":
    st.title("🎬 Create a New Video")
    with st.form("create_project_form"):
        topic = st.text_input("Video topic", placeholder="Understanding acne")
        col1, col2 = st.columns(2)
        with col1:
            language = st.selectbox("Language", ["English", "Hindi", "Hinglish"])
            duration = st.selectbox("Duration (minutes)", [1, 2, 3, 5, 8, 10], index=2)
            platform = st.selectbox(
                "Platform", ["Instagram Reels", "YouTube Shorts", "YouTube"]
            )
        with col2:
            style = st.selectbox(
                "Content style",
                ["Educational", "Myth vs Fact", "Explainer", "Tips and Advice", "Storytelling"],
            )
            audience = st.selectbox(
                "Target audience",
                ["General public", "Patients", "Medical students", "Healthcare professionals"],
            )
        submitted = st.form_submit_button("Create Project", use_container_width=True)
    if submitted:
        if not topic.strip():
            st.error("Please enter a topic.")
        else:
            project_id = save_project({
                "topic": topic.strip(), "language": language,
                "duration": duration, "platform": platform,
                "style": style, "audience": audience,
            })
            st.session_state.current_project_id = project_id
            st.success(f"Project created: {topic.strip()}")
            st.rerun()


# ----------------------------- SCRIPT STUDIO -----------------------------

elif selected_page == "Script Studio":
    st.title("📝 Script Studio")
    if not projects:
        st.warning("Create a project first.")
    else:
        project = select_project(
            projects, "script_project_selector",
            st.session_state.current_project_id,
        )
        st.session_state.current_project_id = project["id"]
        # Keyed widget values are loaded from DB when switching project.
        if st.session_state.script_editor_project_id != project["id"]:
            st.session_state.script_prompt_value = project.get("prompt") or ""
            st.session_state.script_text_value = project.get("script") or ""
            st.session_state.scene_text_value = project.get("scenes") or ""
            st.session_state.script_approved_value = bool(project.get("approved"))
            st.session_state.script_editor_project_id = project["id"]

        st.info(
            f"**{project['topic']}** · {project.get('duration')} min · "
            f"{project.get('audience')}"
        )
        language = st.selectbox(
            "Script language", ["English", "Hindi", "Hinglish"],
            key="script_language",
        )
        tone = st.selectbox(
            "Narration tone",
            ["Friendly and conversational", "Professional and authoritative",
             "Simple and beginner-friendly", "Engaging and storytelling"],
            key="script_tone",
        )
        if st.button("✨ Build AI script prompt", use_container_width=True):
            st.session_state.script_prompt_value = f"""
You are an experienced medical science communicator creating an educational dermatology video.

VIDEO BRIEF
Topic: {project['topic']}
Language: {language}
Duration: {project.get('duration')} minutes
Audience: {project.get('audience')}
Style: {project.get('style')}
Platform: {project.get('platform')}
Narration tone: {tone}

MEDICAL REQUIREMENTS
- Use medically accurate, evidence-based information.
- Never invent studies, references, statistics or DOI numbers.
- Distinguish established facts from uncertain evidence.
- Avoid unsupported treatment claims and guaranteed results.
- Do not diagnose viewers.
- Include relevant safety advice and red flags.
- Flag claims that require clinician verification.
- The final script must be reviewed by a qualified clinician.

OUTPUT
1. Video concept and title ideas.
2. Three opening hooks.
3. Complete natural narration.
4. Scene-by-scene plan with timings, voiceover, visuals and on-screen text.
5. Medical fact-check checklist.
6. Genuine references only, with verifiable details.
7. Production checklist.
"""
            st.session_state.script_approved_value = False

        st.subheader("AI prompt")
        st.text_area(
            "Edit or copy this prompt", key="script_prompt_value", height=250
        )
        st.download_button(
            "Download script prompt",
            data=st.session_state.script_prompt_value,
            file_name="dermastudio_script_prompt.txt",
            mime="text/plain",
        )
        st.caption("Use the prompt with your preferred AI writing assistant, then paste its response below.")
        st.subheader("Narration script")
        st.text_area(
            "Write or paste your narration",
            key="script_text_value", height=320,
        )
        word_count = len(st.session_state.script_text_value.split())
        st.caption(f"Word count: {word_count}")
        st.download_button(
            "Download narration",
            data=st.session_state.script_text_value,
            file_name="dermastudio_narration.txt",
            mime="text/plain",
        )
        st.subheader("Scene breakdown")
        st.text_area(
            "Plan scenes, voiceover and visuals",
            key="scene_text_value", height=260,
            placeholder="Scene 1\nDuration:\nNarration:\nVisual:\nOn-screen text:\n",
        )
        st.download_button(
            "Download scene plan",
            data=st.session_state.scene_text_value,
            file_name="dermastudio_scene_plan.txt",
            mime="text/plain",
        )
        st.checkbox(
            "I have reviewed this script for clinical accuracy.",
            key="script_approved_value",
        )
        if st.button("💾 Save all script changes", use_container_width=True):
            update_project(
                project["id"],
                st.session_state.script_prompt_value,
                st.session_state.script_text_value,
                st.session_state.scene_text_value,
                st.session_state.script_approved_value,
            )
            st.success("Prompt, narration and scene plan saved.")
        st.warning(
            "AI-generated medical content is not automatically accurate. Verify "
            "clinical claims and references before publication."
        )


# ----------------------------- PUBLISHING KIT -----------------------------

elif selected_page == "Publishing Kit":
    st.title("📣 Publishing Kit")
    st.write(
        "Prepare platform-ready titles, captions and hashtags from your saved "
        "project. Review every medical statement before posting."
    )
    if not projects:
        st.warning("Create a project first.")
    else:
        project = select_project(
            projects, "publishing_project_selector",
            st.session_state.current_project_id,
        )
        st.session_state.current_project_id = project["id"]
        saved = get_project(project["id"]) or {}
        st.caption(
            f"{project['topic']} · {project.get('platform') or 'Platform not set'}"
        )

        platform_choice = st.selectbox(
            "Publishing platform",
            ["Instagram Reels", "YouTube Shorts", "YouTube"],
            index=["Instagram Reels", "YouTube Shorts", "YouTube"].index(
                project.get("platform")
                if project.get("platform") in ["Instagram Reels", "YouTube Shorts", "YouTube"]
                else "Instagram Reels"
            ),
            key=f"publishing_platform_{project['id']}",
        )
        topic_text = project["topic"].strip()
        topic_tag = re.sub(r"[^A-Za-z0-9]", "", topic_text.title())

        if st.button(
            "✨ Build publishing pack",
            use_container_width=True,
            key=f"build_publishing_pack_{project['id']}",
        ):
            title_options = [
                f"{topic_text}: What You Should Know",
                f"Understanding {topic_text}",
                f"{topic_text} Explained Simply",
            ]
            caption = (
                f"{topic_text} — explained in a simple, evidence-aware way.\n\n"
                "This video is for education and awareness. Individual symptoms and "
                "treatment decisions can vary; please seek advice from a qualified "
                "healthcare professional for personal concerns.\n\n"
                "Save this video for revision and share it with someone who may find "
                "the information useful.\n\n"
                "#Dermatology #SkinHealth #MedicalEducation"
            )
            if platform_choice == "YouTube":
                caption += "\n\nSubscribe for more evidence-based dermatology education."
            elif platform_choice == "YouTube Shorts":
                caption += "\n\nFollow for more short dermatology explainers."
            else:
                caption += "\n\nFollow for more dermatology learning."
            hashtags = [
                "#Dermatology", "#SkinHealth", "#Dermatologist",
                "#MedicalEducation", "#SkinEducation", "#HealthLiteracy",
                "#" + topic_tag if topic_tag else "#SkinCare",
            ]
            pinned = (
                "What would you like explained next? Leave your question below. "
                "Please don't share private medical details in the comments."
            )
            st.session_state[f"publishing_titles_{project['id']}"] = "\n".join(
                f"{i + 1}. {value}" for i, value in enumerate(title_options)
            )
            st.session_state[f"publishing_caption_{project['id']}"] = caption
            st.session_state[f"publishing_hashtags_{project['id']}"] = " ".join(hashtags)
            st.session_state[f"publishing_pinned_{project['id']}"] = pinned

        title_key = f"publishing_titles_{project['id']}"
        caption_key = f"publishing_caption_{project['id']}"
        hashtag_key = f"publishing_hashtags_{project['id']}"
        pinned_key = f"publishing_pinned_{project['id']}"
        st.subheader("Title ideas")
        titles_value = st.text_area(
            "Edit your title options",
            key=title_key,
            height=100,
            placeholder="Build the publishing pack to generate title ideas.",
        )
        st.subheader("Caption")
        caption_value = st.text_area(
            "Edit your caption",
            key=caption_key,
            height=190,
            placeholder="Your platform caption will appear here.",
        )
        st.subheader("Hashtags")
        hashtags_value = st.text_area(
            "Edit hashtags",
            key=hashtag_key,
            height=75,
        )
        st.subheader("Pinned comment")
        pinned_value = st.text_area(
            "Edit pinned comment",
            key=pinned_key,
            height=75,
        )
        publishing_bundle = (
            f"PROJECT: {project['topic']}\nPLATFORM: {platform_choice}\n\n"
            f"TITLE IDEAS\n{titles_value}\n\nCAPTION\n{caption_value}"
            f"\n\nHASHTAGS\n{hashtags_value}\n\nPINNED COMMENT\n{pinned_value}"
        )
        st.download_button(
            "⬇️ Download publishing pack",
            data=publishing_bundle,
            file_name=f"DermaStudio_Publishing_Pack_{project['id']}.txt",
            mime="text/plain",
            use_container_width=True,
            disabled=not any([titles_value.strip(), caption_value.strip(), hashtags_value.strip()]),
            key=f"download_publishing_pack_{project['id']}",
        )
        if not (saved.get("script") or "").strip():
            st.info("Save a narration script in Script Studio to keep the publishing workflow together.")
        st.warning(
            "These are starter templates, not a substitute for medical fact-checking. "
            "Avoid patient-specific advice, promises of results, or unverified claims. "
            "Check platform policies and any applicable professional advertising rules."
        )


# ----------------------------- VOICE STUDIO -----------------------------

elif selected_page == "Voice Studio":
    st.title("🎙️ Voice Studio")
    st.write("Prepare narration for recording or a future text-to-speech integration.")
    voice_text = st.text_area(
        "Paste narration", height=260,
        placeholder="Paste your approved narration here.",
    )
    col1, col2 = st.columns(2)
    with col1:
        st.selectbox("Language", ["English", "Hindi", "Hinglish"])
    with col2:
        st.selectbox("Delivery style", ["Calm", "Friendly", "Professional", "Energetic"])
    if voice_text.strip():
        st.download_button(
            "Download narration for recording",
            data=voice_text,
            file_name="voiceover_script.txt",
            mime="text/plain",
            use_container_width=True,
        )
    st.info(
        "Voice Studio helps prepare and export narration text. "
        "AI text-to-speech generation and voice selection are available in Video Editor."
    )


# ----------------------------- VISUAL STUDIO -----------------------------

elif selected_page == "Visual Studio":
    st.title("🖼️ Visual Studio")
    st.write("Generate, upload, organise, search and reuse project visuals.")
    if not projects:
        st.warning("Create a project first.")
    else:
        project = select_project(
            projects, "visual_project_selector",
            st.session_state.current_project_id,
        )
        project_id = project["id"]
        st.session_state.current_project_id = project_id

        if gemini_ready():
            st.success(
                f"Gemini API key detected · configured model: {GEMINI_IMAGE_MODEL}"
            )
            st.caption(
                "Key presence is confirmed; model access, available quota and billing status "
                "are checked only when you request image generation."
            )
        else:
            st.error(
                "Gemini API key missing. Add GEMINI_API_KEY to Codespaces Secrets."
            )

        tab_one, tab_openverse, tab_batch, tab_scene_images, tab_planner, tab_gallery = st.tabs([
            "Image Generator", "Free Image Library", "Batch Generator",
            "Scene-to-Image", "Scene Planner", "My Assets"
        ])
        dimensions = {
            "9:16 - Reels / Shorts": (768, 1360),
            "16:9 - YouTube": (1360, 768),
            "1:1 - Square": (1024, 1024),
        }
        styles = [
            "Mixed / hybrid", "Photorealistic", "3D medical illustration",
            "Clean infographic", "Cinematic", "Minimal editorial",
        ]

        with tab_one:
            st.subheader("Generate one image")
            style = st.selectbox("Visual style", styles, key="one_style")
            category = st.selectbox(
                "Visual category",
                ["Medical illustration", "Skin anatomy", "Dermatology concept",
                 "Skincare product scene", "Lifestyle / B-roll",
                 "Abstract background", "Educational background"],
                key="one_category",
            )
            ratio = st.selectbox("Aspect ratio", list(dimensions), key="one_ratio")
            title = st.text_input("Asset name (optional)", key="one_asset_title")
            prompt = st.text_area(
                "Describe the image",
                placeholder="Example: Accurate educational 3D illustration of the skin layers, neutral background, no labels.",
                height=130,
                key="one_prompt",
            )
            if st.button("✨ Generate image", use_container_width=True):
                if not prompt.strip():
                    st.warning("Enter an image description.")
                elif not gemini_ready():
                    st.error("Gemini API key is missing.")
                else:
                    width, height = dimensions[ratio]
                    final_prompt = (
                        f"Style: {style}. Category: {category}. Create a polished "
                        "educational visual. No text, labels, logos or watermarks. "
                        "Avoid misleading medical details. " + prompt.strip()
                    )
                    try:
                        with st.spinner("Generating image..."):
                            image_bytes = generate_gemini_image(
                                final_prompt, width, height, steps=4
                            )
                            asset_id = save_asset(
                                project_id, image_bytes, final_prompt, style,
                                source="Gemini", title=title or prompt[:55],
                            )
                        st.success("Image generated and saved.")
                        st.image(image_bytes, use_container_width=True)
                        st.download_button(
                            "Download generated image",
                            data=image_bytes,
                            file_name=f"dermastudio_{asset_id}.png",
                            mime="image/png",
                            key=f"new_image_download_{asset_id}",
                        )
                    except Exception as exc:
                        st.error(f"Image generation failed: {exc}")

        with tab_openverse:
            st.subheader("Free, openly licensed image library")
            st.caption(
                "Search Openverse for images filtered for commercial reuse. "
                "Each saved asset keeps its creator, source and license details. "
                "Check the original license page before publishing."
            )
            openverse_query = st.text_input(
                "Search for a visual",
                placeholder="e.g. skin anatomy, hair follicle illustration, skincare routine",
                key="openverse_query",
            )
            if st.button(
                "Search free image library",
                key="openverse_search",
                use_container_width=True,
                disabled=not openverse_query.strip(),
            ):
                try:
                    with st.spinner("Searching openly licensed images..."):
                        st.session_state["openverse_results"] = search_openverse_images(
                            openverse_query, limit=8
                        )
                    st.session_state["openverse_error"] = ""
                except Exception as exc:
                    st.session_state["openverse_results"] = []
                    st.session_state["openverse_error"] = str(exc)

            if st.session_state.get("openverse_error"):
                st.error(st.session_state["openverse_error"])
            results = st.session_state.get("openverse_results", [])
            if results:
                st.caption(f"{len(results)} results found.")
                for item in results:
                    with st.container(border=True):
                        image_col, details_col = st.columns([1, 2])
                        with image_col:
                            st.image(item["thumbnail"], use_container_width=True)
                        with details_col:
                            st.markdown(f"**{html.escape(item['title'])}**")
                            st.write(f"Creator: {item['creator']}")
                            st.write(
                                f"License: {item['license']} "
                                f"{item['license_version']}".strip()
                            )
                            if item["source_url"]:
                                st.markdown(
                                    f"[Open original source]({item['source_url']})"
                                )
                            if item["license_url"]:
                                st.markdown(
                                    f"[View license]({item['license_url']})"
                                )
                            if st.button(
                                "Save image to this project's assets",
                                key=f"openverse_save_{item['id']}",
                                use_container_width=True,
                            ):
                                try:
                                    with st.spinner("Importing image and license details..."):
                                        image_bytes, extension = download_openverse_image(item)
                                        attribution = (
                                            f"Title: {item['title']}\n"
                                            f"Creator: {item['creator']}\n"
                                            f"License: {item['license']} {item['license_version']}\n"
                                            f"License URL: {item['license_url']}\n"
                                            f"Original source: {item['source_url']}\n"
                                            f"Provider: {item['provider']}\n"
                                            f"Attribution: {item['attribution']}"
                                        )
                                        asset_id = save_asset(
                                            project_id,
                                            image_bytes,
                                            attribution,
                                            "Open-license image",
                                            source="Openverse",
                                            title=item["title"][:80],
                                            extension=extension,
                                        )
                                    st.success(
                                        f"Saved as asset #{asset_id}. License details "
                                        "are stored with the asset."
                                    )
                                except Exception as exc:
                                    st.error(f"Could not import this image: {exc}")
            elif st.session_state.get("openverse_results") is not None:
                st.info("No results found. Try a broader search term.")

        with tab_batch:
            st.subheader("Batch generate up to 3 visuals")
            batch_style = st.selectbox("Batch style", styles, key="batch_style")
            batch_ratio = st.selectbox(
                "Batch aspect ratio", list(dimensions), key="batch_ratio"
            )
            prompts = st.text_area(
                "One image prompt per line", height=160, key="batch_prompts"
            )
            if st.button("⚡ Generate batch", use_container_width=True):
                prompt_list = [p.strip() for p in prompts.splitlines() if p.strip()]
                if not prompt_list:
                    st.warning("Enter at least one prompt.")
                elif len(prompt_list) > 3:
                    st.warning("Batch generation is limited to 3 images per run.")
                elif not gemini_ready():
                    st.error("Gemini API key is missing.")
                else:
                    width, height = dimensions[batch_ratio]
                    progress = st.progress(0)
                    successes = 0
                    for index, item in enumerate(prompt_list):
                        final_prompt = (
                            f"Style: {batch_style}. Educational visual, no text, "
                            f"labels, logos or watermarks. {item}"
                        )
                        try:
                            with st.spinner(f"Generating {index + 1}/{len(prompt_list)}..."):
                                image_bytes = generate_gemini_image(
                                    final_prompt, width, height, steps=4
                                )
                                save_asset(
                                    project_id, image_bytes, final_prompt,
                                    batch_style, source="Gemini batch",
                                    title=item[:55],
                                )
                            successes += 1
                        except Exception as exc:
                            st.error(f"Image {index + 1} failed: {exc}")
                        progress.progress((index + 1) / len(prompt_list))
                    st.success(f"Saved {successes} of {len(prompt_list)} images.")


        with tab_scene_images:
            st.subheader("Automatic Scene-to-Image Studio")
            st.write(
                "Generate a separate visual for each scene in your saved "
                "scene breakdown. Edit prompts before generating."
            )

            saved_project = get_project(project_id) or {}
            scene_items = parse_scene_blocks(
                saved_project.get("scenes") or "",
                saved_project.get("script") or "",
            )

            if not scene_items:
                st.info(
                    "No scenes found. Open Script Studio, add a scene "
                    "breakdown with headings such as Scene 1, Scene 2, "
                    "then save your changes."
                )
            else:
                st.success(f"{len(scene_items)} scene(s) detected.")

                st.subheader("Project-wide visual identity")
                profile_col1, profile_col2 = st.columns(2)
                with profile_col1:
                    visual_style = st.selectbox(
                        "Consistent art style",
                        ["Premium 3D medical illustration", "Photorealistic editorial",
                         "Clean 2D infographic", "Cinematic documentary", "Minimal editorial"],
                        key=f"scene_visual_style_{project_id}",
                    )
                    visual_palette = st.selectbox(
                        "Colour palette",
                        ["Warm ivory, deep navy and muted teal",
                         "Clinical white, cool blue and slate",
                         "Soft beige, sage green and charcoal",
                         "Dark navy, cyan and soft white",
                         "Warm neutral, terracotta and cream"],
                        key=f"scene_visual_palette_{project_id}",
                    )
                with profile_col2:
                    visual_background = st.selectbox(
                        "Background treatment",
                        ["Clean soft neutral studio background",
                         "Bright clinical white background",
                         "Soft gradient background",
                         "Dark cinematic background",
                         "Natural real-world environment"],
                        key=f"scene_visual_background_{project_id}",
                    )
                    scene_ratio = st.selectbox(
                        "Image aspect ratio",
                        list(dimensions),
                        key=f"phase5_ratio_{project_id}",
                    )

                style_profile = {
                    "style": visual_style,
                    "palette": visual_palette,
                    "background": visual_background,
                }
                if st.button(
                    "Apply visual identity to all scene prompts",
                    key=f"apply_visual_identity_{project_id}",
                    use_container_width=True,
                ):
                    for item in scene_items:
                        item_number = item["number"]
                        category_key = f"scene_visual_type_{project_id}_{item_number}"
                        prompt_key = f"phase5_prompt_{project_id}_{item_number}"
                        category = st.session_state.get(
                            category_key, recommend_visual_type(item)
                        )
                        st.session_state[prompt_key] = make_scene_image_prompt(
                            saved_project, item, style_profile, category
                        )
                    st.success("Updated every scene prompt with the selected visual identity.")

                selected_numbers = []
                scene_prompt_keys = {}

                for scene in scene_items:
                    number = scene["number"]
                    prompt_key = f"phase5_prompt_{project_id}_{number}"
                    check_key = f"phase5_check_{project_id}_{number}"

                    category_key = f"scene_visual_type_{project_id}_{number}"
                    suggested_visual = recommend_visual_type(scene)
                    visual_categories = [
                        "3D skin anatomy illustration",
                        "Microscopic / histology-style illustration",
                        "Mechanism / pathway diagram",
                        "Clinical condition educational visual",
                        "Skincare routine / product scene",
                        "Lifestyle / clinic B-roll",
                        "Minimal editorial concept visual",
                        "3D medical illustration",
                    ]
                    if category_key not in st.session_state:
                        st.session_state[category_key] = (
                            suggested_visual if suggested_visual in visual_categories
                            else "3D medical illustration"
                        )
                    if prompt_key not in st.session_state:
                        st.session_state[prompt_key] = make_scene_image_prompt(
                            saved_project, scene, style_profile,
                            st.session_state[category_key]
                        )

                    with st.expander(
                        f"Scene {number}: {scene['title']}",
                        expanded=(number == scene_items[0]["number"]),
                    ):
                        st.caption(f"Auto visual recommendation: {suggested_visual}")
                        st.selectbox(
                            "Visual type for this scene",
                            visual_categories,
                            key=category_key,
                        )
                        st.checkbox(
                            "Include this scene in bulk generation",
                            value=True,
                            key=check_key,
                        )
                        st.text_area(
                            "Image prompt (editable)",
                            key=prompt_key,
                            height=140,
                        )
                        if scene.get("body"):
                            st.caption(scene["body"][:450])

                        if st.button(
                            f"Generate / Regenerate Scene {number}",
                            key=f"phase5_single_{project_id}_{number}",
                            use_container_width=True,
                            disabled=not gemini_ready(),
                        ):
                            prompt = st.session_state[prompt_key].strip()
                            if not prompt:
                                st.error("Please enter an image prompt.")
                            else:
                                width, height = dimensions[scene_ratio]
                                try:
                                    with st.spinner(
                                        f"Generating scene {number}..."
                                    ):
                                        image_bytes = generate_gemini_image(
                                            prompt, width, height, steps=4
                                        )
                                        asset_id = save_asset(
                                            project_id,
                                            image_bytes,
                                            prompt,
                                            "Scene visual",
                                            source="Gemini scene generation",
                                            title=(
                                                f"Scene {number:02d} - "
                                                f"{scene['title'][:40]}"
                                            ),
                                        )
                                    st.success(
                                        f"Scene image saved as asset #{asset_id}."
                                    )
                                    st.image(
                                        image_bytes,
                                        use_container_width=True
                                    )
                                except Exception as exc:
                                    st.error(f"Generation failed: {exc}")

                    scene_prompt_keys[number] = prompt_key
                    if st.session_state.get(check_key, True):
                        selected_numbers.append(number)

                st.divider()
                st.subheader("Bulk scene generation")
                st.caption(
                    "Generate up to 10 selected scenes per run. "
                    "Each image is saved separately in My Assets."
                )

                if st.button(
                    "Generate all selected scene images",
                    key=f"phase5_bulk_{project_id}",
                    use_container_width=True,
                    disabled=not gemini_ready() or not selected_numbers,
                ):
                    if len(selected_numbers) > 10:
                        st.error(
                            "Select no more than 10 scenes for each run."
                        )
                    else:
                        width, height = dimensions[scene_ratio]
                        scene_map = {
                            item["number"]: item for item in scene_items
                        }
                        progress = st.progress(0)
                        successes = 0
                        failures = []

                        for index, number in enumerate(selected_numbers):
                            scene = scene_map[number]
                            prompt = st.session_state[
                                scene_prompt_keys[number]
                            ].strip()

                            try:
                                if not prompt:
                                    raise ValueError("Image prompt is empty.")

                                with st.spinner(
                                    f"Generating scene {number} "
                                    f"({index + 1}/{len(selected_numbers)})..."
                                ):
                                    image_bytes = generate_gemini_image(
                                        prompt, width, height, steps=4
                                    )
                                    save_asset(
                                        project_id,
                                        image_bytes,
                                        prompt,
                                        "Scene visual",
                                        source="Gemini scene generation",
                                        title=(
                                            f"Scene {number:02d} - "
                                            f"{scene['title'][:40]}"
                                        ),
                                    )
                                successes += 1
                            except Exception as exc:
                                failures.append(f"Scene {number}: {exc}")

                            progress.progress(
                                (index + 1) / len(selected_numbers)
                            )

                        st.success(
                            f"Generated and saved {successes} of "
                            f"{len(selected_numbers)} selected images."
                        )
                        for failure in failures:
                            st.error(failure)
                        st.rerun()

                st.divider()
                st.subheader("Generated scene images")
                scene_assets = [
                    item for item in load_assets(project_id)
                    if (item.get("source") or "").startswith(("Cloudflare scene generation", "Gemini scene generation", "Openverse"))
                ]

                if not scene_assets:
                    st.info("Your generated scene images will appear here.")
                else:
                    for asset in scene_assets:
                        path = Path(asset["filename"])
                        if path.exists():
                            st.markdown(
                                f"**{asset.get('title') or 'Scene visual'}**"
                            )
                            st.image(str(path), use_container_width=True)
                            st.download_button(
                                "Download image",
                                data=path.read_bytes(),
                                file_name=path.name,
                                mime="image/png",
                                key=f"phase5_download_{asset['id']}",
                            )
                        else:
                            st.warning(
                                f"Image file missing for asset #{asset['id']}."
                            )

        with tab_planner:
            st.subheader("Scene visual planner")
            saved_project = get_project(project_id) or {}
            scenes = saved_project.get("scenes") or ""
            if scenes:
                st.text_area("Saved scene breakdown", value=scenes, height=180, disabled=True)
            else:
                st.info("Add a scene breakdown in Script Studio first.")
            visual_notes = st.text_area(
                "Visual direction and shot ideas",
                height=160,
                key="visual_planner_notes",
                placeholder="Scene 1: close-up skin texture...\nScene 2: skin barrier illustration...",
            )
            if visual_notes.strip():
                st.download_button(
                    "Download visual plan",
                    data=visual_notes,
                    file_name="visual_plan.txt",
                    mime="text/plain",
                )

        with tab_gallery:
            st.subheader("My Assets")
            filter_scope = st.radio(
                "Show assets", ["This project", "All projects"],
                horizontal=True, key="asset_scope",
            )
            search_text = st.text_input(
                "Search by image name, prompt or project", key="asset_search"
            )
            selected_assets = load_assets(
                project_id if filter_scope == "This project" else None,
                search_text,
            )
            st.caption(f"{len(selected_assets)} asset(s) found.")
            if not selected_assets:
                st.info("No matching images yet. Generate or upload an image.")
            for asset in selected_assets:
                with st.container(border=True):
                    asset_path = Path(asset["filename"])
                    head1, head2 = st.columns([3, 1])
                    with head1:
                        st.markdown(f"**{asset.get('title') or 'Untitled visual'}**")
                        st.caption(
                            f"{asset.get('project_topic') or 'Project unavailable'} · "
                            f"{asset.get('created') or ''} · "
                            f"{asset.get('visual_style') or ''} · "
                            f"{asset.get('source') or ''}"
                        )
                    with head2:
                        st.caption(f"Asset #{asset['id']}")
                    if asset_path.exists():
                        st.image(str(asset_path), use_container_width=True)
                        st.download_button(
                            "⬇️ Download",
                            data=asset_path.read_bytes(),
                            file_name=asset_path.name,
                            mime="image/png",
                            key=f"asset_download_{asset['id']}",
                        )
                    else:
                        st.error("Image file is missing from workspace storage.")
                    with st.expander("Details and asset actions"):
                        st.write(asset.get("prompt") or "No prompt saved.")
                        new_title = st.text_input(
                            "Rename asset",
                            value=asset.get("title") or "",
                            key=f"rename_text_{asset['id']}",
                        )
                        if st.button("Save name", key=f"rename_btn_{asset['id']}"):
                            if new_title.strip():
                                rename_asset(asset["id"], new_title)
                                st.success("Asset renamed.")
                                st.rerun()
                            else:
                                st.warning("Asset name cannot be empty.")
                        other_projects = [
                            p for p in projects if p["id"] != asset["project_id"]
                        ]
                        if other_projects:
                            destination_map = project_labels(other_projects)
                            destination_label = st.selectbox(
                                "Reuse in another project",
                                list(destination_map.keys()),
                                key=f"reuse_dest_{asset['id']}",
                            )
                            if st.button(
                                "Copy image to selected project",
                                key=f"reuse_btn_{asset['id']}",
                            ):
                                try:
                                    reuse_asset(
                                        asset["id"],
                                        destination_map[destination_label]["id"],
                                    )
                                    st.success("A separate copy was added to that project.")
                                    st.rerun()
                                except Exception as exc:
                                    st.error(f"Could not reuse image: {exc}")
                        else:
                            st.caption("Create another project to reuse this image elsewhere.")
                        confirm_delete = st.checkbox(
                            "I understand this permanently deletes this saved asset",
                            key=f"confirm_delete_{asset['id']}",
                        )
                        if st.button(
                            "Delete asset",
                            key=f"delete_asset_{asset['id']}",
                            type="secondary",
                            disabled=not confirm_delete,
                        ):
                            delete_asset(asset["id"])
                            st.success("Asset deleted.")
                            st.rerun()

            st.divider()
            st.subheader("Upload an existing visual")
            uploaded = st.file_uploader(
                "Choose PNG, JPG, JPEG or WEBP",
                type=["png", "jpg", "jpeg", "webp"],
                key="asset_upload",
            )
            upload_title = st.text_input("Name for uploaded image", key="upload_title")
            if uploaded is not None and st.button(
                "Save uploaded image", key="save_upload"
            ):
                ext = Path(uploaded.name).suffix.lower()
                try:
                    save_asset(
                        project_id, uploaded.getvalue(),
                        f"Uploaded file: {uploaded.name}",
                        "Uploaded", source="Upload",
                        title=upload_title or Path(uploaded.name).stem,
                        extension=ext,
                    )
                    st.success("Upload saved to this project.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not save upload: {exc}")

    st.warning(
        "Medical safety: generated images are illustrative, not clinical evidence. "
        "Check anatomy, morphology and treatment depictions before publishing. "
        "Do not upload identifiable patient images or records to third-party services "
        "without appropriate authorization."
    )


# ----------------------------- VIDEO EDITOR -----------------------------

elif selected_page == "Video Editor":
    st.title("🎞️ Video Editor")
    st.write("Prepare a production handoff for your video.")
    if not projects:
        st.info("Create a project first.")
    else:
        project = select_project(
            projects, "editor_project_selector",
            st.session_state.current_project_id,
        )
        saved = get_project(project["id"]) or {}
        st.subheader(project["topic"])
        editor_scene_assets = [
            item for item in load_assets(project["id"])
            if (item.get("source") or "").startswith(("Cloudflare scene generation", "Gemini scene generation", "Openverse"))
        ]
        st.subheader("Generated scene visuals")
        if editor_scene_assets:
            for item in editor_scene_assets:
                image_path = Path(item["filename"])
                if image_path.exists():
                    st.markdown(f"**{item.get('title') or 'Scene visual'}**")
                    st.image(str(image_path), use_container_width=True)
                    st.download_button(
                        "Download for video editing",
                        data=image_path.read_bytes(),
                        file_name=image_path.name,
                        mime="image/png",
                        key=f"editor_scene_download_{item['id']}",
                    )
        else:
            st.info(
                "No scene images yet. Generate them in Visual Studio → "
                "Scene-to-Image."
            )
        st.write("**Narration status:** " + (
            "Script saved" if (saved.get("script") or "").strip() else "No script saved"
        ))
        st.write("**Scene plan status:** " + (
            "Scene plan saved" if (saved.get("scenes") or "").strip() else "No scene plan saved"
        ))
        if saved.get("script"):
            st.download_button(
                "Download narration for editing",
                data=saved["script"],
                file_name="narration.txt",
                mime="text/plain",
            )
        if saved.get("scenes"):
            st.download_button(
                "Download scene plan for editing",
                data=saved["scenes"],
                file_name="scene_plan.txt",
                mime="text/plain",
            )
    # PHASE 7: AUTOMATED VIDEO PRODUCTION
    # Reload the renderer on Streamlit reruns so updated function signatures
    # are not hidden by Python's module cache.
    import importlib as _importlib
    import video_renderer as _video_renderer
    _video_renderer = _importlib.reload(_video_renderer)
    parse_scene_plan = _video_renderer.parse_scene_plan
    render_video = _video_renderer.render_video
    get_elevenlabs_voices = _video_renderer.get_elevenlabs_voices
    generate_elevenlabs_narration = _video_renderer.generate_elevenlabs_narration
    import shutil as _shutil

    st.divider()
    st.header("🎬 Automatic Video Production")
    st.caption(
        "AI narration, cinematic image motion, smooth transitions "
        "and optional background music."
    )

    scene_items = parse_scene_plan(saved.get("scenes") or "")
    project_assets = load_assets(project["id"])
    image_assets = [
        a for a in project_assets
        if Path(a["filename"]).exists()
        and Path(a["filename"]).suffix.lower()
        in [".png", ".jpg", ".jpeg", ".webp"]
    ]

    if not scene_items:
        st.warning(
            "No numbered scenes found. Add Scene 1, Scene 2, etc. "
            "in Script Studio and save the scene breakdown."
        )
    elif not image_assets:
        st.warning("Generate or upload scene images in Visual Studio first.")
    else:
        st.caption(
            f"{len(scene_items)} scenes detected · "
            f"{len(image_assets)} saved images available."
        )

        ratio_label = st.selectbox(
            "Video format",
            ["9:16", "16:9", "1:1"],
            key=f"phase7_ratio_{project['id']}",
        )

        st.subheader("Phase 8 production controls")
        motion_style = st.selectbox(
            "Image motion",
            ["Gentle zoom", "Dynamic zoom", "Slow pan", "Static"],
            index=0, key=f"phase8_motion_{project['id']}",
        )
        transition_style = st.selectbox(
            "Scene transition",
            ["Fade", "Dissolve", "Wipe left", "Slide left", "Circle open"],
            index=0, key=f"phase8_transition_{project['id']}",
        )
        transition_duration = st.slider(
            "Transition duration (seconds)", 0.1, 1.5, 0.6, 0.1,
            key=f"phase8_transition_duration_{project['id']}",
        )
        audio_col1, audio_col2 = st.columns(2)
        with audio_col1:
            voice_volume = st.slider(
                "Narration volume", 0.0, 2.0, 1.0, 0.05,
                key=f"phase8_voice_volume_{project['id']}",
            )
        with audio_col2:
            music_volume = st.slider(
                "Background music volume", 0.0, 1.0, 0.12, 0.01,
                key=f"phase8_music_volume_{project['id']}",
            )
        audio_fade = st.slider(
            "Audio fade in/out (seconds)", 0.1, 5.0, 0.8, 0.1,
            key=f"phase8_audio_fade_{project['id']}",
        )

        st.subheader("Subtitle style")
        subtitle_font_family = st.selectbox(
            "Subtitle font",
            ["DejaVu Sans", "Liberation Sans", "Lato", "DejaVu Sans Condensed",
             "DejaVu Serif", "Liberation Serif", "DejaVu Sans Mono"],
            index=0,
            key=f"phase7_subtitle_font_{project['id']}",
        )
        subtitle_font_size = st.slider(
            "Font size", min_value=14, max_value=48, value=22, step=1,
            help="Choose a readable subtitle size. The default is intentionally compact.",
            key=f"phase7_subtitle_size_{project['id']}",
        )
        subtitle_position = st.selectbox(
            "Subtitle position", ["Bottom", "Centre", "Top"], index=0,
            key=f"phase7_subtitle_position_{project['id']}",
        )
        subtitle_animation = st.selectbox(
            "Subtitle animation",
            ["None", "Fade", "Pop", "Slide up", "Slide down", "Slide left", "Zoom in", "Bounce"],
            index=1,
            key=f"phase7_subtitle_animation_{project['id']}",
        )

        preview_text = next(
            (scene.get("narration", "").strip() for scene in scene_items
             if scene.get("narration", "").strip()),
            "Your subtitles will look like this",
        )
        preview_text = " ".join(preview_text.split())
        if len(preview_text) > 105:
            preview_text = preview_text[:102].rsplit(" ", 1)[0] + "..."
        preview_text_html = html.escape(preview_text)
        preview_font_css = {
            "DejaVu Sans": "'DejaVu Sans', Arial, sans-serif",
            "Liberation Sans": "'Liberation Sans', Arial, sans-serif",
            "Lato": "Lato, Arial, sans-serif",
            "DejaVu Sans Condensed": "'DejaVu Sans', Arial, sans-serif",
            "DejaVu Serif": "Georgia, serif",
            "Liberation Serif": "'Liberation Serif', Georgia, serif",
            "DejaVu Sans Mono": "'DejaVu Sans Mono', monospace",
        }.get(subtitle_font_family, "Arial, sans-serif")
        preview_vertical = {"Bottom": "flex-end", "Centre": "center", "Top": "flex-start"}[subtitle_position]
        preview_animation_css = {
            "None": "none",
            "Fade": "subtitleFade 1.8s ease-in-out infinite",
            "Pop": "subtitlePop 1.8s ease-in-out infinite",
            "Slide up": "subtitleUp 1.8s ease-in-out infinite",
            "Slide down": "subtitleDown 1.8s ease-in-out infinite",
            "Slide left": "subtitleLeft 1.8s ease-in-out infinite",
            "Zoom in": "subtitleZoom 1.8s ease-in-out infinite",
            "Bounce": "subtitleBounce 1.8s ease-in-out infinite",
        }[subtitle_animation]
        st.markdown("**Live preview**")
        st.markdown(
            f"""
            <style>
            @keyframes subtitleFade {{ 0%,100% {{opacity:.35}} 25%,75% {{opacity:1}} }}
            @keyframes subtitlePop {{ 0%,100% {{transform:scale(.82)}} 35%,75% {{transform:scale(1)}} }}
            @keyframes subtitleUp {{ 0%,100% {{transform:translateY(18px);opacity:.4}} 35%,75% {{transform:translateY(0);opacity:1}} }}
            @keyframes subtitleDown {{ 0%,100% {{transform:translateY(-18px);opacity:.4}} 35%,75% {{transform:translateY(0);opacity:1}} }}
            @keyframes subtitleLeft {{ 0%,100% {{transform:translateX(24px);opacity:.4}} 35%,75% {{transform:translateX(0);opacity:1}} }}
            @keyframes subtitleZoom {{ 0%,100% {{transform:scale(.65);opacity:.4}} 35%,75% {{transform:scale(1);opacity:1}} }}
            @keyframes subtitleBounce {{ 0%,100% {{transform:translateY(0)}} 35% {{transform:translateY(-13px)}} 60% {{transform:translateY(0)}} 75% {{transform:translateY(-5px)}} }}
            .derma-subtitle-stage {{height:230px;background:linear-gradient(135deg,#20242c,#414956);border-radius:12px;padding:18px;display:flex;flex-direction:column;justify-content:{preview_vertical};align-items:center;overflow:hidden;}}
            .derma-subtitle-text {{font-family:{preview_font_css};font-size:{subtitle_font_size}px;color:white;font-weight:700;text-align:center;line-height:1.25;text-shadow:0 2px 3px #000,1px 1px 3px #000,-1px -1px 2px #000;max-width:95%;animation:{preview_animation_css};}}
            </style>
            <div class="derma-subtitle-stage"><div class="derma-subtitle-text">{preview_text_html}</div></div>
            """,
            unsafe_allow_html=True,
        )
        st.caption("Live preview updates as you change settings. The same style is applied to the rendered MP4.")

        selected_images = []
        visual_qc_blocking_issues = []
        asset_labels = {
            f"Asset #{a['id']} — {a.get('title') or Path(a['filename']).name}": a
            for a in image_assets
        }
        labels = list(asset_labels.keys())

        st.subheader("1. Review scene-to-image matching")
        for scene in scene_items:
            match = next(
                (
                    label for label, asset in asset_labels.items()
                    if __import__("re").search(
                        rf"\bscene\s*0?{scene['number']}\b",
                        asset.get("title") or "",
                        __import__("re").I,
                    )
                ),
                labels[0],
            )
            chosen = st.selectbox(
                f"Scene {scene['number']}: {scene['title']} "
                f"({scene['duration']:g} sec)",
                labels,
                index=labels.index(match),
                key=f"phase7_asset_{project['id']}_{scene['number']}",
            )
            selected_images.append(asset_labels[chosen]["filename"])

            if scene["narration"]:
                st.caption("Narration: " + scene["narration"])
            else:
                st.warning(
                    f"Scene {scene['number']} has no Narration line. "
                    "Add one in Script Studio for AI voiceover and subtitles."
                )

        st.subheader("🔎 Phase 16 — Pre-render visual quality check")
        st.caption(
            "Checks image files and source resolution against the selected video format. "
            "This does not assess clinical accuracy or whether an illustration depicts the script correctly."
        )
        qc_rows = []
        for scene, image_path in zip(scene_items, selected_images):
            result = inspect_source_image(image_path, ratio_label)
            qc_rows.append((scene["number"], result))
            if not result["ok"]:
                visual_qc_blocking_issues.append(
                    f"Scene {scene['number']}: {result['message']}"
                )

        for scene_number, result in qc_rows:
            if not result["ok"]:
                st.error(
                    f"Scene {scene_number} · {result['dimensions']} · {result['message']}"
                )
            elif result.get("warning"):
                st.warning(
                    f"Scene {scene_number} · {result['dimensions']} · "
                    f"Canvas fit: {result['fit']} · {result['message']}"
                )
            else:
                st.success(
                    f"Scene {scene_number} · {result['dimensions']} · "
                    f"Canvas fit: {result['fit']} · {result['message']}"
                )

        if visual_qc_blocking_issues:
            st.error(
                "Rendering is paused because one or more selected scene images are missing or unreadable. "
                "Choose a valid image for each affected scene."
            )
        elif any(result.get("warning") for _, result in qc_rows):
            st.info("You can continue with resolution warnings, but a higher-resolution source may look better.")
        else:
            st.success("All selected scene images passed the technical file and resolution checks.")

        # Check that scenes do not accidentally reuse the same still image.
        normalized_images = [
            str(Path(path).resolve()) for path in selected_images
        ]
        repeated_paths = {
            path for path in normalized_images
            if normalized_images.count(path) > 1
        }
        has_duplicate_visuals = bool(repeated_paths)
        allow_repeated_visuals = True
        if has_duplicate_visuals:
            duplicate_scenes = []
            for image_path in repeated_paths:
                scene_numbers = [
                    str(scene_items[index]["number"])
                    for index, path in enumerate(normalized_images)
                    if path == image_path
                ]
                duplicate_scenes.append("Scenes " + ", ".join(scene_numbers))
            st.warning(
                "Visual repetition detected: " + "; ".join(duplicate_scenes)
                + ". Choose different images where possible to keep the video varied."
            )
            allow_repeated_visuals = st.checkbox(
                "I intentionally want to reuse these images and allow rendering.",
                value=False,
                key=f"allow_repeated_visuals_{project['id']}",
            )
        else:
            st.success("Each scene has a different selected image.")

        st.subheader("2. Scene-aware motion director")
        st.caption(
            "Choose a motion treatment for each scene. Auto uses the scene's "
            "topic to select a free FFmpeg pan/zoom effect; no video-generation "
            "API or extra subscription is required."
        )
        scene_motion_styles = []
        motion_choices = [
            "Auto (scene-aware)", "Gentle zoom", "Dynamic zoom",
            "Slow pan", "Static",
        ]
        for scene in scene_items:
            suggested_motion = recommend_scene_motion(scene)
            motion_choice = st.selectbox(
                f"Scene {scene['number']}: {scene['title']} — suggested: {suggested_motion}",
                motion_choices,
                index=0,
                key=f"phase9_scene_motion_{project['id']}_{scene['number']}",
            )
            scene_motion_styles.append(
                suggested_motion if motion_choice == "Auto (scene-aware)"
                else motion_choice
            )

        st.subheader("3. Narration")
        narration_mode = st.radio(
            "Choose narration source",
            ["Generate AI narration", "Upload my own narration"],
            horizontal=True,
            key=f"phase7_narration_mode_{project['id']}",
        )

        voice_path = None
        voice_id = None

        if narration_mode == "Generate AI narration":
            narration_text = "\n\n".join(
                scene["narration"]
                for scene in scene_items
                if scene.get("narration")
            )

            if not narration_text.strip():
                st.error(
                    "No narration text was found. Add Narration: lines "
                    "to your scene breakdown before generating AI voice."
                )
            elif not __import__("os").getenv("ELEVENLABS_API_KEY"):
                st.error(
                    "ElevenLabs API key not found. Add "
                    "ELEVENLABS_API_KEY in Codespaces Secrets, then "
                    "restart your Codespace."
                )
            else:
                try:
                    voices = get_elevenlabs_voices()
                    voice_options = {
                        f"{v['name']} ({v['category'] or 'voice'})": v["id"]
                        for v in voices
                    }
                    selected_voice = st.selectbox(
                        "Choose AI voice",
                        list(voice_options.keys()),
                        key=f"phase7_voice_{project['id']}",
                    )
                    voice_id = voice_options[selected_voice]
                    st.caption(
                        "Narration is generated from the saved scene narration. "
                        "The multilingual v2 model is used."
                    )
                except Exception as exc:
                    st.error(f"Could not load ElevenLabs voices: {exc}")

        else:
            narration_upload = st.file_uploader(
                "Upload your narration",
                type=["mp3", "wav", "m4a"],
                key=f"phase7_voice_upload_{project['id']}",
            )
            if narration_upload:
                audio_dir = Path("dermastudio_audio")
                audio_dir.mkdir(exist_ok=True)
                voice_path = audio_dir / (
                    f"project_{project['id']}_uploaded_narration"
                    + Path(narration_upload.name).suffix.lower()
                )
                voice_path.write_bytes(narration_upload.getvalue())

        st.subheader("3. Background music")
        music_upload = st.file_uploader(
            "Optional background music",
            type=["mp3", "wav", "m4a"],
            key=f"phase7_music_{project['id']}",
        )
        st.caption(
            "Music is mixed quietly beneath narration. Use only audio "
            "you own or are licensed to use."
        )

        st.subheader("4. Publishing and clinical review")
        script_is_approved = bool(saved.get("approved"))
        if script_is_approved:
            st.success("Script review marked complete in Script Studio.")
        else:
            st.warning(
                "The script is not yet marked as clinically reviewed. "
                "Return to Script Studio, complete the review, and save it."
            )

        review_col1, review_col2 = st.columns(2)
        with review_col1:
            claims_checked = st.checkbox(
                "Clinical claims and references have been checked against reliable sources.",
                key=f"preflight_claims_{project['id']}",
            )
            visuals_checked = st.checkbox(
                "Every visual has been inspected for anatomical accuracy and context.",
                key=f"preflight_visuals_{project['id']}",
            )
        with review_col2:
            audio_checked = st.checkbox(
                "Narration and subtitles have been reviewed for accuracy and synchronisation.",
                key=f"preflight_audio_{project['id']}",
            )
            rights_checked = st.checkbox(
                "All images, music and other media have appropriate reuse permissions and attribution.",
                key=f"preflight_rights_{project['id']}",
            )

        final_review_complete = all([
            script_is_approved, claims_checked, visuals_checked,
            audio_checked, rights_checked,
        ])
        if not final_review_complete:
            st.info(
                "Complete the human review checklist before rendering. "
                "This is a workflow safeguard, not an automated medical validation."
            )

        if not _shutil.which("ffmpeg"):
            st.error(
                "FFmpeg is not installed. In the Codespaces terminal run: "
                "sudo apt-get update && sudo apt-get install -y ffmpeg"
            )
        else:
            render_clicked = st.button(
                "🚀 Generate narrated video",
                key=f"phase7_render_{project['id']}",
                use_container_width=True,
                disabled=(
                    not final_review_complete
                    or bool(visual_qc_blocking_issues)
                    or (has_duplicate_visuals and not allow_repeated_visuals)
                    or (
                        narration_mode == "Generate AI narration"
                        and (
                            not any(s.get("narration") for s in scene_items)
                            or not voice_id
                        )
                    )
                    or (
                        narration_mode != "Generate AI narration"
                        and voice_path is None
                    )
                ),
            )

            if render_clicked:
                try:
                    render_dir = Path("dermastudio_renders")
                    render_dir.mkdir(exist_ok=True)
                    audio_dir = Path("dermastudio_audio")
                    audio_dir.mkdir(exist_ok=True)

                    if narration_mode == "Generate AI narration":
                        voice_path = audio_dir / (
                            f"project_{project['id']}_elevenlabs.mp3"
                        )
                        with st.spinner(
                            "Generating AI narration with ElevenLabs..."
                        ):
                            generate_elevenlabs_narration(
                                narration_text,
                                voice_id,
                                voice_path,
                            )

                    elif voice_path is None:
                        raise ValueError("Please upload your narration audio.")

                    music_path = None
                    if music_upload:
                        music_path = audio_dir / (
                            f"project_{project['id']}_music"
                            + Path(music_upload.name).suffix.lower()
                        )
                        music_path.write_bytes(music_upload.getvalue())

                    output = render_dir / (
                        f"project_{project['id']}_"
                        f"{ratio_label.replace(':', 'x')}_phase7.mp4"
                    )

                    with st.spinner(
                        "Creating motion, transitions, subtitles and audio. "
                        "Keep this page open until rendering finishes..."
                    ):
                        render_video(
                            scene_items,
                            selected_images,
                            output,
                            ratio_label,
                            voice_path,
                            music_path,
                            subtitle_font_size=subtitle_font_size,
                            subtitle_position=subtitle_position,
                            subtitle_animation=subtitle_animation,
                            subtitle_font_family=subtitle_font_family,
                            motion_style=motion_style,
                            scene_motion_styles=scene_motion_styles,
                            transition_style=transition_style,
                            transition_duration=transition_duration,
                            voice_volume=voice_volume,
                            music_volume=music_volume,
                            audio_fade=audio_fade,
                        )

                    st.success("Your video has been rendered successfully.")

                    # Phase 8 technical quality report (not a clinical review).
                    subtitle_file = output.with_suffix(".srt")
                    report = _video_renderer.inspect_render(
                        output, ratio_label, subtitle_file
                    )
                    st.subheader("🔎 Technical quality check")
                    report_cols = st.columns(3)
                    report_cols[0].metric("Duration", f"{report['duration_seconds']} sec")
                    report_cols[1].metric("Resolution", report["resolution"])
                    report_cols[2].metric("File size", f"{report['file_size_mb']} MB")
                    for check_name, passed in report["checks"]:
                        (st.success if passed else st.warning)(
                            ("✓ " if passed else "⚠ ") + check_name
                        )
                    st.caption(
                        "This automated check covers file/stream properties only. "
                        "It cannot verify medical accuracy, image anatomy, narration quality "
                        "or whether captions faithfully represent the audio."
                    )

                    # Create a reusable vertical cover from the first selected scene.
                    try:
                        thumbnail_path = output.with_name(output.stem + "_thumbnail.jpg")
                        _video_renderer.generate_thumbnail(
                            selected_images[0], thumbnail_path, project["topic"]
                        )
                        st.subheader("🖼️ Thumbnail studio")
                        st.image(str(thumbnail_path), caption="Generated 9:16 cover", width=280)
                        st.download_button(
                            "⬇️ Download thumbnail",
                            data=thumbnail_path.read_bytes(),
                            file_name=thumbnail_path.name,
                            mime="image/jpeg",
                            key=f"phase8_thumbnail_{project['id']}",
                        )
                    except Exception as thumb_error:
                        st.warning(f"Thumbnail could not be generated: {thumb_error}")

                    subtitle_file = output.with_suffix(".srt")
                    if subtitle_file.exists() and subtitle_file.stat().st_size:
                        st.download_button(
                            "⬇️ Download subtitles (.srt)",
                            data=subtitle_file.read_bytes(),
                            file_name=subtitle_file.name,
                            mime="text/plain",
                            key=f"phase7_srt_{project['id']}",
                        )

                    # Build an editing handoff bundle. Instagram Edits imports
                    # individual media files, not a ZIP project; this bundle
                    # keeps all source media together for manual import.
                    bundle_buffer = io.BytesIO()
                    included = set()
                    with zipfile.ZipFile(bundle_buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
                        def add_bundle_file(file_path, archive_name):
                            path = Path(file_path) if file_path else None
                            if path and path.exists() and path.is_file():
                                key = str(path.resolve())
                                if key not in included:
                                    bundle.write(path, archive_name)
                                    included.add(key)

                        add_bundle_file(output, f"01_Final_Video/{output.name}")
                        add_bundle_file(voice_path, "02_Narration/narration_audio" + Path(voice_path).suffix)
                        add_bundle_file(music_path, "03_Background_Music/" + Path(music_path).name if music_path else None)
                        add_bundle_file(subtitle_file, "04_Subtitles/" + subtitle_file.name)

                        for index, image_file in enumerate(selected_images, start=1):
                            add_bundle_file(
                                image_file,
                                f"05_Scene_Images/scene_{index:02d}" + Path(image_file).suffix,
                            )

                        bundle.writestr("06_Project_Text/narration_script.txt", saved.get("script") or "")
                        bundle.writestr("06_Project_Text/scene_plan.txt", saved.get("scenes") or "")

                        # Preserve Openverse attribution details alongside exported media.
                        selected_paths = set()
                        for image_file in selected_images:
                            try:
                                selected_paths.add(str(Path(image_file).resolve()))
                            except OSError:
                                pass

                        attribution_entries = []
                        for asset in load_assets(project["id"]):
                            try:
                                asset_path = str(Path(asset.get("filename") or "").resolve())
                            except OSError:
                                continue
                            if asset_path not in selected_paths:
                                continue
                            if (asset.get("source") or "").lower() != "openverse":
                                continue

                            metadata = (asset.get("prompt") or "").strip()
                            attribution_entries.append(
                                f"Title: {asset.get('title') or 'Untitled image'}\n"
                                f"Asset file: {Path(asset_path).name}\n"
                                f"{metadata or 'Attribution metadata was not saved.'}\n"
                                + ("-" * 60)
                            )

                        if attribution_entries:
                            attribution_text = (
                                "OPENVERSE IMAGE ATTRIBUTION AND LICENCE RECORD\n"
                                "Verify the original source and current licence terms before publication.\n\n"
                                + "\n\n".join(attribution_entries)
                                + "\n"
                            )
                        else:
                            attribution_text = (
                                "No selected Openverse images were detected in this export.\n"
                                "For other media, verify that you have permission to reuse it.\n"
                            )
                        bundle.writestr(
                            "07_Licences_and_Attribution/IMAGE_ATTRIBUTION.txt",
                            attribution_text,
                        )

                        bundle.writestr(
                            "README_IMPORT_TO_EDITS.txt",
                            "INSTAGRAM EDITS HANDOFF\n\n"
                            "1. Extract this ZIP on your phone.\n"
                            "2. Open Instagram Edits and create a new project.\n"
                            "3. Import 01_Final_Video for quick fine-tuning, OR import "
                            "the scene images and narration separately to rebuild/edit.\n"
                            "4. The SRT file is provided as a reference; Edits may not "
                            "import SRT captions as editable captions, so add or recreate "
                            "captions inside Edits if needed.\n\n"
                            "The ZIP is a media handoff bundle, not a native Edits project. "
                            "The final MP4 is flattened; separate source files are included "
                            "where available. Review medical content before publishing.\n",
                        )

                    st.download_button(
                        "📦 Export for Instagram Edits (ZIP)",
                        data=bundle_buffer.getvalue(),
                        file_name=f"DermaStudio_Edits_Project_{project['id']}.zip",
                        mime="application/zip",
                        key=f"phase7_edits_bundle_{project['id']}",
                        use_container_width=True,
                    )

                except Exception as exc:
                    st.error(f"Video generation failed: {exc}")

        # Keep the latest rendered reel visible after Streamlit reruns,
        # including after the user taps a download button.
        render_dir = Path("dermastudio_renders")
        saved_renders = sorted(
            render_dir.glob(f"project_{project['id']}_*_phase7.mp4"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        ) if render_dir.exists() else []
        if saved_renders:
            latest_render = saved_renders[0]
            st.divider()
            st.subheader("🎬 Saved video for this project")
            st.video(str(latest_render))
            st.download_button(
                "⬇️ Download finished MP4",
                data=latest_render.read_bytes(),
                file_name=latest_render.name,
                mime="video/mp4",
                key=f"phase7_download_saved_{project['id']}",
                use_container_width=True,
            )
            st.caption(
                "This rendered video is kept in the project render folder. "
                "The My Assets gallery currently lists visual assets (images), "
                "not finished MP4 renders."
            )

    st.info(
        "Review the finished video before publishing. AI narration subtitles "
        "use ElevenLabs word-level timing; uploaded-audio subtitles use "
        "estimated scene timing. Verify all medical narration, subtitles "
        "and illustrations."
    )


# ----------------------------- MY PROJECTS -----------------------------

elif selected_page == "My Projects":
    st.title("📁 My Projects")
    projects = load_projects()
    if not projects:
        st.info("You haven't created any projects yet.")
    for p in projects:
        with st.expander(f"{p['topic']} — Project #{p['id']}"):
            st.write(f"**Language:** {p.get('language')}")
            st.write(f"**Duration:** {p.get('duration')} minutes")
            st.write(f"**Platform:** {p.get('platform')}")
            st.write(f"**Style:** {p.get('style')}")
            st.write(f"**Audience:** {p.get('audience')}")
            st.write(f"**Created:** {p.get('created')}")
            st.write("**Script:** " + ("Saved" if p.get("script") else "Not yet saved"))
            st.write("**Medical review:** " + (
                "Marked reviewed by user" if p.get("approved") else "Not marked reviewed"
            ))
            project_assets = load_assets(p["id"])
            st.write(f"**Saved visuals:** {len(project_assets)}")
            if st.button("Open in Script Studio", key=f"open_project_{p['id']}"):
                st.session_state.current_project_id = p["id"]
                st.session_state.script_editor_project_id = None
                st.session_state.navigation_request = "Script Studio"
                st.rerun()
            confirm = st.checkbox(
                "I understand deleting this project also deletes its saved visuals",
                key=f"confirm_project_delete_{p['id']}",
            )
            if st.button(
                "Delete project",
                key=f"delete_project_{p['id']}",
                disabled=not confirm,
            ):
                delete_project(p["id"])
                if st.session_state.current_project_id == p["id"]:
                    st.session_state.current_project_id = None
                st.success("Project and its associated visual assets deleted.")
                st.rerun()


# ----------------------------- FOOTER -----------------------------

st.divider()
st.caption(
    "DermaStudio · Educational dermatology content workspace · "
    "Review medical information before publication."
)