import streamlit as st
import sqlite3
import os
import json
import base64
import urllib.request
import urllib.error
import shutil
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
        cur = conn.execute("""
            INSERT INTO projects
            (topic, language, duration, platform, style, audience, created)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            data["topic"], data["language"], data["duration"],
            data["platform"], data["style"], data["audience"],
            datetime.now().strftime("%d %b %Y, %I:%M %p"),
        ))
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
               source="Cloudflare", title=None, extension=".png"):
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


init_database()


# ----------------------------- CLOUDFLARE -----------------------------

def cloudflare_ready():
    return bool(
        os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        and os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    )


def generate_cloudflare_image(prompt, width, height, steps=4):
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not account_id or not api_token:
        raise RuntimeError(
            "Cloudflare credentials are missing. Add CLOUDFLARE_ACCOUNT_ID "
            "and CLOUDFLARE_API_TOKEN to Codespaces Secrets, then restart."
        )

    url = CLOUDFLARE_ENDPOINT.format(account_id=account_id)
    payload = {
        "prompt": prompt[:2048],
        "steps": min(int(steps), 8)
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            content_type = response.headers.get("Content-Type", "")
            body = response.read()
        if content_type.startswith("image/"):
            return body
        data = json.loads(body.decode("utf-8"))
        if data.get("success") is False:
            errors = data.get("errors", [])
            message = "; ".join(
                str(item.get("message", item)) for item in errors
            ) or "Cloudflare reported an unsuccessful request."
            raise RuntimeError(message)
        result = data.get("result", data)
        image_b64 = None
        if isinstance(result, dict):
            image_b64 = (
                result.get("image") or result.get("image_b64")
                or result.get("data")
            )
        if isinstance(image_b64, str):
            if image_b64.startswith("data:") and "," in image_b64:
                image_b64 = image_b64.split(",", 1)[1]
            return base64.b64decode(image_b64)
        raise RuntimeError(
            "Cloudflare responded, but image data was not in the expected format."
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Cloudflare API error {exc.code}: {detail[:1000]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not connect to Cloudflare: {exc.reason}") from exc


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
    "Visual Studio", "Video Editor", "My Projects",
]
selected_page = st.radio(
    "Navigation", pages, horizontal=True,
    label_visibility="collapsed", key="navigation",
)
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
        st.session_state.navigation = "Create Video"
        st.rerun()
    st.subheader("Recent projects")
    if projects:
        for p in projects[:5]:
            st.write(
                f"**{p['topic']}** · {p.get('platform') or ''} · "
                f"Created {p.get('created') or ''}"
            )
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
        "Voice recording and text-to-speech generation are not connected yet. "
        "This page currently helps prepare and export narration."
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

        if cloudflare_ready():
            st.success("Cloudflare credentials detected.")
        else:
            st.error(
                "Cloudflare credentials missing. Check Codespaces Secrets "
                "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN."
            )

        tab_one, tab_batch, tab_planner, tab_gallery = st.tabs([
            "Image Generator", "Batch Generator", "Scene Planner", "My Assets"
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
                elif not cloudflare_ready():
                    st.error("Cloudflare credentials are missing.")
                else:
                    width, height = dimensions[ratio]
                    final_prompt = (
                        f"Style: {style}. Category: {category}. Create a polished "
                        "educational visual. No text, labels, logos or watermarks. "
                        "Avoid misleading medical details. " + prompt.strip()
                    )
                    try:
                        with st.spinner("Generating image..."):
                            image_bytes = generate_cloudflare_image(
                                final_prompt, width, height, steps=4
                            )
                            asset_id = save_asset(
                                project_id, image_bytes, final_prompt, style,
                                source="Cloudflare", title=title or prompt[:55],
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
                elif not cloudflare_ready():
                    st.error("Cloudflare credentials are missing.")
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
                                image_bytes = generate_cloudflare_image(
                                    final_prompt, width, height, steps=4
                                )
                                save_asset(
                                    project_id, image_bytes, final_prompt,
                                    batch_style, source="Cloudflare batch",
                                    title=item[:55],
                                )
                            successes += 1
                        except Exception as exc:
                            st.error(f"Image {index + 1} failed: {exc}")
                        progress.progress((index + 1) / len(prompt_list))
                    st.success(f"Saved {successes} of {len(prompt_list)} images.")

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
    st.info(
        "Timeline editing, automatic subtitles, audio mixing and MP4 rendering "
        "are not connected yet. This page currently provides production handoff files."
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
                st.session_state.navigation = "Script Studio"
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