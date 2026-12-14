import streamlit as st
import sqlite3
import os
import json
import base64
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from uuid import uuid4

# ==========================================
# DERMASTUDIO - PHASE 4 VISUAL STUDIO
# Existing project database is preserved.
# ==========================================

st.set_page_config(
    page_title="Dermatology Video Studio",
    page_icon="🧴",
    layout="wide",
    initial_sidebar_state="collapsed"
)

DB_NAME = "dermastudio.db"
ASSET_DIR = Path("dermastudio_assets")
ASSET_DIR.mkdir(exist_ok=True)

MODEL_ID = "@cf/black-forest-labs/flux-1-schnell"
CLOUDFLARE_ENDPOINT = (
    "https://api.cloudflare.com/client/v4/accounts/"
    "{account_id}/ai/run/" + MODEL_ID
)

# ==========================================
# DATABASE
# ==========================================

def get_connection():
    return sqlite3.connect(DB_NAME)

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
        # Separate table: does not change or overwrite existing projects table.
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

def load_projects():
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM projects ORDER BY id DESC"
        ).fetchall()
        return [dict(row) for row in rows]

def save_project(project):
    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO projects (
                topic, language, duration, platform,
                style, audience, created
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            project["topic"],
            project["language"],
            project["duration"],
            project["platform"],
            project["style"],
            project["audience"],
            project["created"]
        ))
        return cursor.lastrowid

def update_project(project_id, prompt, script, scenes, approved):
    with get_connection() as conn:
        conn.execute("""
            UPDATE projects
            SET prompt=?, script=?, scenes=?, approved=?
            WHERE id=?
        """, (prompt, script, scenes, int(approved), project_id))

def delete_project(project_id):
    with get_connection() as conn:
        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
        rows = conn.execute(
            "SELECT filename FROM visual_assets WHERE project_id=?",
            (project_id,)
        ).fetchall()
        conn.execute("DELETE FROM visual_assets WHERE project_id=?", (project_id,))
    for (filename,) in rows:
        try:
            Path(filename).unlink(missing_ok=True)
        except Exception:
            pass

def save_asset(project_id, image_bytes, prompt, visual_style, source="Cloudflare"):
    project_folder = ASSET_DIR / str(project_id)
    project_folder.mkdir(parents=True, exist_ok=True)
    filename = project_folder / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:8]}.png"
    filename.write_bytes(image_bytes)
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO visual_assets
            (project_id, filename, prompt, visual_style, created, source)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            project_id, str(filename), prompt, visual_style,
            datetime.now().strftime("%d %b %Y, %I:%M %p"), source
        ))
    return str(filename)

def load_assets(project_id=None):
    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        if project_id is None:
            rows = conn.execute(
                "SELECT * FROM visual_assets ORDER BY id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM visual_assets WHERE project_id=? ORDER BY id DESC",
                (project_id,)
            ).fetchall()
        return [dict(row) for row in rows]

init_database()

# ==========================================
# SESSION DATA
# ==========================================

if "projects" not in st.session_state:
    st.session_state.projects = load_projects()

defaults = {
    "current_project_id": None,
    "current_topic": "",
    "generated_prompt": "",
    "script_text": "",
    "scene_text": "",
    "script_approved": False,
    "navigation": "Dashboard",
    "visual_prompt": "",
    "visual_style": "Mixed / hybrid",
    "last_generated_asset": None
}
for key, value in defaults.items():
    if key not in st.session_state:
        st.session_state[key] = value

def refresh_projects():
    st.session_state.projects = load_projects()

def load_project_into_editor(project):
    st.session_state.current_project_id = project["id"]
    st.session_state.current_topic = project["topic"]
    st.session_state.generated_prompt = project.get("prompt", "")
    st.session_state.script_text = project.get("script", "")
    st.session_state.scene_text = project.get("scenes", "")
    st.session_state.script_approved = bool(project.get("approved", 0))

# ==========================================
# CLOUDFLARE IMAGE GENERATION
# ==========================================

def generate_cloudflare_image(prompt, width, height, steps=4):
    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()

    if not account_id or not api_token:
        raise RuntimeError(
            "Cloudflare credentials are missing. Check GitHub Codespaces Secrets "
            "and restart the Codespace."
        )

    url = CLOUDFLARE_ENDPOINT.format(account_id=account_id)
    payload = {
        "prompt": prompt[:2048],
        "width": int(width),
        "height": int(height),
        "steps": int(steps)
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json"
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            content_type = response.headers.get("Content-Type", "")
            body = response.read()

        # Some Workers AI responses return raw image bytes.
        if content_type.startswith("image/"):
            return body

        # Other response paths return JSON with a base64 image.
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
                result.get("image")
                or result.get("image_b64")
                or result.get("data")
            )
        if isinstance(image_b64, str):
            # Remove a data URI prefix if one is present.
            if "," in image_b64 and image_b64.startswith("data:"):
                image_b64 = image_b64.split(",", 1)[1]
            return base64.b64decode(image_b64)

        raise RuntimeError(
            "Cloudflare responded, but the image data was not in the expected format."
        )

    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Cloudflare API error {exc.code}: {detail[:1200]}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not connect to Cloudflare: {exc.reason}"
        ) from exc

# ==========================================
# DESIGN
# ==========================================

st.markdown("""
<style>
.stApp { background: #f8f9fc; color: #25243a; }
header[data-testid="stHeader"] { background: #f8f9fc; }
.block-container { padding-top: 1.5rem; max-width: 1250px; }
.hero {
    background: linear-gradient(120deg, #ffffff, #f0edff);
    border: 1px solid #e7e2ff; border-radius: 20px;
    padding: 28px; margin-bottom: 22px;
}
.hero h1 { color: #282344; }
.metric-card {
    background: white; border: 1px solid #e9eaf1;
    border-radius: 15px; padding: 18px;
}
.metric-label { color: #85859a; font-size: 14px; }
.metric-value { color: #292543; font-size: 26px; font-weight: 700; }
.section-title {
    color: #292543; font-size: 22px; font-weight: 700; margin-top: 24px;
}
div.stButton > button {
    border-radius: 10px; background: #7257d9; color: white;
    border: 1px solid #7257d9; min-height: 42px; font-weight: 600;
}
div.stButton > button:hover { background: #5c43bd; color: white; }
</style>
""", unsafe_allow_html=True)

# ==========================================
# HEADER AND NAVIGATION
# ==========================================

left, right = st.columns([1, 2])
with left:
    st.markdown("## 🧴 DermaStudio")
with right:
    st.markdown(
        "<p style='text-align:right;color:#85859a;padding-top:12px;'>"
        "Your dermatology content workspace</p>",
        unsafe_allow_html=True
    )
st.divider()

pages = [
    "Dashboard", "Create Video", "Script Studio", "Voice Studio",
    "Visual Studio", "Video Editor", "My Projects"
]
selected_page = st.radio(
    "Navigation", pages, horizontal=True,
    label_visibility="collapsed", key="navigation"
)

# ==========================================
# DASHBOARD
# ==========================================

if selected_page == "Dashboard":
    st.markdown("""
    <div class="hero">
        <h1>Welcome to DermaStudio ✨</h1>
        <p>Your workspace for creating educational
        dermatology and skincare videos.</p>
    </div>
    """, unsafe_allow_html=True)

    c1, c2, c3 = st.columns(3)
    with c1:
        st.markdown(
            f"<div class='metric-card'><div class='metric-label'>Total Projects</div>"
            f"<div class='metric-value'>{len(st.session_state.projects)}</div></div>",
            unsafe_allow_html=True
        )
    with c2:
        st.markdown(
            "<div class='metric-card'><div class='metric-label'>Videos Exported</div>"
            "<div class='metric-value'>0</div></div>", unsafe_allow_html=True
        )
    with c3:
        st.markdown(
            "<div class='metric-card'><div class='metric-label'>Workspace Status</div>"
            "<div class='metric-value' style='font-size:20px;'>Ready to create</div></div>",
            unsafe_allow_html=True
        )

    st.markdown("<div class='section-title'>Start something new</div>", unsafe_allow_html=True)
    if st.button("＋ Create a New Video", use_container_width=True):
        st.session_state.navigation = "Create Video"
        st.rerun()

    st.markdown("<div class='section-title'>Recent projects</div>", unsafe_allow_html=True)
    if st.session_state.projects:
        for project in st.session_state.projects[:5]:
            st.write(
                f"📝 **{project['topic']}** — {project['language']} — "
                f"{project['duration']} minutes"
            )
    else:
        st.info("No projects yet. Create your first video project.")

# ==========================================
# CREATE VIDEO
# ==========================================

elif selected_page == "Create Video":
    st.title("🎬 Create a New Video")
    st.write("Set up your next dermatology or skincare video.")

    with st.form("video_form"):
        topic = st.text_input("Video topic", placeholder="Example: Understanding acne")
        c1, c2 = st.columns(2)
        with c1:
            language = st.selectbox("Video language", ["English", "Hindi", "Hinglish"])
            duration = st.selectbox("Video duration (minutes)", [1, 2, 3, 5, 8, 10], index=2)
        with c2:
            platform = st.selectbox(
                "Platform", ["Instagram Reels", "YouTube Shorts", "YouTube"]
            )
            style = st.selectbox(
                "Content style",
                ["Educational", "Myth vs Fact", "Explainer", "Tips and Advice", "Storytelling"]
            )
        audience = st.selectbox(
            "Target audience",
            ["General public", "Patients", "Medical students", "Healthcare professionals"]
        )
        submitted = st.form_submit_button("Create Project", use_container_width=True)

        if submitted:
            if not topic.strip():
                st.error("Please enter a video topic.")
            else:
                project = {
                    "topic": topic.strip(), "language": language,
                    "duration": duration, "platform": platform, "style": style,
                    "audience": audience,
                    "created": datetime.now().strftime("%d %b %Y")
                }
                project_id = save_project(project)
                refresh_projects()
                st.session_state.current_project_id = project_id
                st.session_state.current_topic = topic.strip()
                st.session_state.generated_prompt = ""
                st.session_state.script_text = ""
                st.session_state.scene_text = ""
                st.session_state.script_approved = False
                st.success("Your project has been saved!")
                st.write(f"**Topic:** {topic}")
                st.write(f"**Language:** {language}")
                st.write(f"**Duration:** {duration} minutes")
                st.write(f"**Platform:** {platform}")
                st.write(f"**Style:** {style}")
                st.write(f"**Audience:** {audience}")

# ==========================================
# SCRIPT STUDIO
# ==========================================

elif selected_page == "Script Studio":
    st.title("📝 Script Studio")
    st.write("Plan, generate, edit and organise your dermatology video script.")
    projects = st.session_state.projects

    if not projects:
        st.warning("Create a video project first before using Script Studio.")
    else:
        st.markdown("### 1. Select your project")
        project_map = {f"{p['topic']} (Project #{p['id']})": p for p in projects}
        labels = list(project_map.keys())
        current_label = next(
            (label for label, p in project_map.items()
             if p["id"] == st.session_state.current_project_id),
            labels[0]
        )
        selected_label = st.selectbox(
            "Choose a project", labels, index=labels.index(current_label)
        )
        selected_project = project_map[selected_label]
        if selected_project["id"] != st.session_state.current_project_id:
            load_project_into_editor(selected_project)
            st.rerun()

        project = selected_project
        topic = project["topic"]
        st.info(f"Current video: {topic}")
        st.markdown("### 2. Prepare your AI script prompt")
        st.write(
            "Copy the prompt into Claude Free, then paste its response into the editor below."
        )
        language = st.selectbox(
            "Script language", ["English", "Hindi", "Hinglish"], key="script_language"
        )
        tone = st.selectbox(
            "Narration tone",
            [
                "Friendly and conversational", "Professional and authoritative",
                "Simple and beginner-friendly", "Engaging and storytelling"
            ],
            key="script_tone"
        )

        if st.button("✨ Generate Script Prompt", use_container_width=True):
            prompt = f"""
You are an experienced medical science communicator creating an educational dermatology video.

VIDEO BRIEF
Topic: {topic}
Language: {language}
Duration: {project['duration']} minutes
Audience: {project['audience']}
Style: {project['style']}
Platform: {project['platform']}
Narration tone: {tone}

MEDICAL REQUIREMENTS
1. Use medically accurate, evidence-based information.
2. Never invent research papers, references or statistics.
3. Distinguish established facts from uncertain evidence.
4. Avoid unsupported treatment claims.
5. Do not promise guaranteed results.
6. Avoid diagnosing viewers.
7. Mention safety warnings where relevant.
8. Flag claims requiring dermatologist verification.
9. Use genuine, verifiable sources when available.
10. Do not claim the script is medically approved.

OUTPUT
PART 1: Video concept and suggested titles.
PART 2: Three engaging opening hooks.
PART 3: Complete natural narration script.
PART 4: Scene-by-scene breakdown with duration, voiceover, suggested visuals,
on-screen text and subtitle emphasis.
PART 5: Medical fact-check table.
PART 6: Genuine references only. Never fabricate citations or DOI numbers.
PART 7: Final production checklist.

The script must be reviewed by a qualified clinician before publication.
"""
            st.session_state.generated_prompt = prompt
            st.session_state.script_language = language
            st.session_state.script_approved = False
            update_project(
                project["id"], prompt, st.session_state.script_text,
                st.session_state.scene_text, False
            )
            st.success("Your AI prompt is ready and saved!")

        if st.session_state.generated_prompt:
            st.markdown("### Your generated prompt")
            edited_prompt = st.text_area(
                "AI prompt", value=st.session_state.generated_prompt,
                height=280, key="generated_prompt_editor"
            )
            if st.button("Update prompt from editor"):
                st.session_state.generated_prompt = edited_prompt
                update_project(
                    project["id"], edited_prompt, st.session_state.script_text,
                    st.session_state.scene_text, st.session_state.script_approved
                )
                st.success("Prompt updated!")
            st.download_button(
                "⬇️ Download AI prompt",
                data=st.session_state.generated_prompt,
                file_name="dermastudio_script_prompt.txt",
                mime="text/plain", use_container_width=True
            )
            st.info("Open Claude Free, paste the prompt, generate your script, and return here.")

        st.divider()
        st.markdown("### 3. Script editor")
        script = st.text_area(
            "Video narration and script", key="script_text", height=350,
            placeholder="Paste your generated script here..."
        )
        word_count = len(script.split()) if script.strip() else 0
        st.caption(f"Word count: {word_count}")
        if script.strip():
            st.download_button(
                "⬇️ Download script", data=script,
                file_name="dermastudio_video_script.txt",
                mime="text/plain", use_container_width=True
            )

        st.divider()
        st.markdown("### 4. Scene planner")
        scenes = st.text_area(
            "Scene breakdown", key="scene_text", height=300,
            placeholder="""Scene 1
Duration:
Narration:
Visual:
On-screen text:

Scene 2
Duration:
Narration:
Visual:
On-screen text:
"""
        )
        if scenes.strip():
            st.download_button(
                "⬇️ Download scene plan", data=scenes,
                file_name="dermastudio_scene_plan.txt",
                mime="text/plain", use_container_width=True
            )

        st.divider()
        if st.button("💾 Save All Changes", use_container_width=True):
            update_project(
                project["id"], st.session_state.generated_prompt,
                script, scenes, st.session_state.script_approved
            )
            st.success("Your prompt, script and scene plan are saved!")

        st.divider()
        st.markdown("### 5. Medical review")
        if st.button("Mark script as reviewed and approved"):
            if not script.strip():
                st.warning("Please enter a script first.")
            else:
                st.session_state.script_approved = True
                update_project(
                    project["id"], st.session_state.generated_prompt,
                    script, scenes, True
                )
                st.success("Marked as reviewed by you.")
        if st.session_state.script_approved:
            st.success("This project is marked as reviewed by you.")
        st.warning(
            "AI-generated medical content is not automatically accurate. "
            "Verify clinical claims and references, and obtain appropriate clinician "
            "review before publication. Do not include identifiable patient information."
        )

# ==========================================
# VOICE STUDIO
# ==========================================

elif selected_page == "Voice Studio":
    st.title("🎙️ Voice Studio")
    st.selectbox("Narration language", ["English", "Hindi", "Hinglish"])
    st.selectbox("Narration style", ["Friendly", "Professional", "Calm", "Energetic"])
    st.info("Free text-to-speech integration will be added later.")

# ==========================================
# VISUAL STUDIO - PHASE 4
# ==========================================

elif selected_page == "Visual Studio":
    st.title("🖼️ Visual Studio")
    st.write("Create, organise and reuse visuals for your dermatology videos.")

    projects = st.session_state.projects
    if not projects:
        st.warning("Create a video project first before using Visual Studio.")
    else:
        project_labels = {
            f"{p['topic']} (Project #{p['id']})": p for p in projects
        }
        visual_labels = list(project_labels.keys())
        current_visual_label = next(
            (label for label, p in project_labels.items()
             if p["id"] == st.session_state.current_project_id),
            visual_labels[0]
        )
        chosen_visual_label = st.selectbox(
            "Choose a project for these visuals",
            visual_labels,
            index=visual_labels.index(current_visual_label),
            key="visual_project_selector"
        )
        visual_project = project_labels[chosen_visual_label]
        visual_project_id = visual_project["id"]
        st.info(f"Visuals will be saved under: {visual_project['topic']}")

        cloudflare_ready = bool(
            os.getenv("CLOUDFLARE_ACCOUNT_ID") and
            os.getenv("CLOUDFLARE_API_TOKEN")
        )
        if cloudflare_ready:
            st.success("Cloudflare credentials detected.")
        else:
            st.error(
                "Cloudflare credentials were not detected. Check your Codespaces "
                "Secrets and restart the Codespace."
            )

        tab_generate, tab_batch, tab_planner, tab_assets = st.tabs([
            "✨ Image Generator", "⚡ Batch Generator",
            "🧩 Scene Visual Planner", "🗂️ My Assets"
        ])

        with tab_generate:
            st.subheader("Generate one image")
            visual_style = st.selectbox(
                "Visual style",
                [
                    "Mixed / hybrid", "Photorealistic", "3D medical illustration",
                    "Clean infographic", "Cinematic", "Minimal editorial"
                ],
                key="single_visual_style"
            )
            visual_type = st.selectbox(
                "Visual category",
                [
                    "Medical illustration", "Skin anatomy", "Dermatology concept",
                    "Skincare product scene", "Lifestyle / B-roll",
                    "Abstract background", "Educational infographic background"
                ],
                key="single_visual_type"
            )
            aspect = st.selectbox(
                "Aspect ratio",
                ["9:16 - Reels / Shorts", "16:9 - YouTube", "1:1 - Square"],
                key="single_aspect"
            )
            aspect_dimensions = {
                "9:16 - Reels / Shorts": (768, 1360),
                "16:9 - YouTube": (1360, 768),
                "1:1 - Square": (1024, 1024)
            }
            prompt_text = st.text_area(
                "Describe the image you want",
                placeholder=(
                    "Example: A clean educational 3D medical illustration "
                    "showing the layers of human skin, accurate proportions, "
                    "soft neutral background, no text or labels."
                ),
                height=130,
                key="single_visual_prompt"
            )
            st.caption(
                "Tip: AI image models can make mistakes in anatomy and text. "
                "Avoid using generated images as clinical evidence."
            )
            if st.button("Generate Image", use_container_width=True, key="generate_one"):
                if not prompt_text.strip():
                    st.warning("Enter an image description first.")
                elif not cloudflare_ready:
                    st.error("Cloudflare credentials are missing.")
                else:
                    width, height = aspect_dimensions[aspect]
                    style_prompt = (
                        "Style direction: " + visual_style + ". "
                        "Visual category: " + visual_type + ". "
                        "Create a polished educational visual. "
                        "Do not include text, labels, logos, watermarks, "
                        "or misleading medical details. "
                    )
                    final_prompt = style_prompt + prompt_text.strip()
                    with st.spinner("Generating your image with Cloudflare..."):
                        try:
                            image_bytes = generate_cloudflare_image(
                                final_prompt, width, height, steps=4
                            )
                            saved_path = save_asset(
                                visual_project_id, image_bytes,
                                final_prompt, visual_style
                            )
                            st.session_state.last_generated_asset = saved_path
                            st.success("Image generated and saved to My Assets!")
                            st.image(image_bytes, caption=prompt_text[:120], use_container_width=True)
                            st.download_button(
                                "⬇️ Download this image",
                                data=image_bytes,
                                file_name=Path(saved_path).name,
                                mime="image/png",
                                use_container_width=True,
                                key="download_single_image"
                            )
                        except Exception as exc:
                            st.error(f"Image generation failed: {exc}")

        with tab_batch:
            st.subheader("Generate a small batch of scene visuals")
            st.write(
                "Enter one image prompt per line. Start with 2 images to test "
                "usage and quality."
            )
            batch_style = st.selectbox(
                "Batch visual style",
                [
                    "Mixed / hybrid", "Photorealistic", "3D medical illustration",
                    "Clean infographic", "Cinematic", "Minimal editorial"
                ],
                key="batch_visual_style"
            )
            batch_aspect = st.selectbox(
                "Batch aspect ratio",
                ["9:16 - Reels / Shorts", "16:9 - YouTube", "1:1 - Square"],
                key="batch_aspect"
            )
            batch_prompts = st.text_area(
                "Scene prompts (one per line)",
                height=180,
                placeholder=(
                    "A clean 3D illustration of the skin barrier, no labels\n"
                    "A calm skincare routine scene with neutral products, no logos"
                ),
                key="batch_prompts"
            )
            if st.button("Generate Batch", use_container_width=True, key="generate_batch"):
                prompts = [line.strip() for line in batch_prompts.splitlines() if line.strip()]
                if not prompts:
                    st.warning("Enter at least one prompt.")
                elif len(prompts) > 3:
                    st.warning("For cost control, batch generation is limited to 3 images per run.")
                elif not cloudflare_ready:
                    st.error("Cloudflare credentials are missing.")
                else:
                    width, height = aspect_dimensions[batch_aspect]
                    progress = st.progress(0)
                    success_count = 0
                    for index, one_prompt in enumerate(prompts):
                        full_prompt = (
                            f"Style direction: {batch_style}. Create a polished "
                            "educational visual. No text, labels, logos, watermarks, "
                            "or misleading medical details. " + one_prompt
                        )
                        try:
                            with st.spinner(f"Generating image {index + 1} of {len(prompts)}..."):
                                image_bytes = generate_cloudflare_image(
                                    full_prompt, width, height, steps=4
                                )
                                save_asset(
                                    visual_project_id, image_bytes,
                                    full_prompt, batch_style
                                )
                            success_count += 1
                        except Exception as exc:
                            st.error(f"Image {index + 1} failed: {exc}")
                        progress.progress((index + 1) / len(prompts))
                    st.success(
                        f"Batch finished: {success_count} of {len(prompts)} images saved. "
                        "Open My Assets to view them."
                    )

        with tab_planner:
            st.subheader("Scene Visual Planner")
            st.write(
                "Use your saved scene breakdown as a starting point for visual planning."
            )
            if st.session_state.scene_text.strip():
                st.text_area(
                    "Current scene breakdown",
                    value=st.session_state.scene_text,
                    height=220,
                    disabled=True,
                    key="visual_scene_readonly"
                )
            else:
                st.info(
                    "No scene breakdown is saved in this session yet. "
                    "Add scenes in Script Studio and save your changes first."
                )
            planner_notes = st.text_area(
                "Visual direction / shot ideas",
                placeholder=(
                    "Scene 1: Opening hook - close-up skin texture, subtle movement.\n"
                    "Scene 2: Skin barrier - clean 3D cross-section illustration."
                ),
                height=180,
                key="visual_planner_notes"
            )
            if planner_notes.strip():
                st.download_button(
                    "⬇️ Download visual plan",
                    data=planner_notes,
                    file_name="dermastudio_visual_plan.txt",
                    mime="text/plain",
                    use_container_width=True
                )

        with tab_assets:
            st.subheader("My Assets")
            st.write("Images generated for this project are saved here.")
            project_assets = load_assets(visual_project_id)
            if project_assets:
                for asset in project_assets:
                    with st.container(border=True):
                        st.caption(
                            f"{asset['created']} · {asset['visual_style']} · {asset['source']}"
                        )
                        asset_path = Path(asset["filename"])
                        if asset_path.exists():
                            st.image(str(asset_path), use_container_width=True)
                            st.download_button(
                                "Download image",
                                data=asset_path.read_bytes(),
                                file_name=asset_path.name,
                                mime="image/png",
                                key=f"asset_download_{asset['id']}"
                            )
                        st.write(asset["prompt"])
            else:
                st.info("No images saved for this project yet.")

            st.divider()
            st.markdown("#### Upload an existing visual")
            uploaded = st.file_uploader(
                "Upload an image to keep with this project",
                type=["png", "jpg", "jpeg", "webp"],
                key="visual_upload"
            )
            if uploaded is not None:
                if st.button("Save uploaded image", key="save_uploaded_visual"):
                    uploaded_bytes = uploaded.getvalue()
                    ext = Path(uploaded.name).suffix.lower()
                    if ext not in [".png", ".jpg", ".jpeg", ".webp"]:
                        ext = ".png"
                    folder = ASSET_DIR / str(visual_project_id)
                    folder.mkdir(parents=True, exist_ok=True)
                    target = folder / f"upload_{uuid4().hex[:10]}{ext}"
                    target.write_bytes(uploaded_bytes)
                    with get_connection() as conn:
                        conn.execute("""
                            INSERT INTO visual_assets
                            (project_id, filename, prompt, visual_style, created, source)
                            VALUES (?, ?, ?, ?, ?, ?)
                        """, (
                            visual_project_id, str(target),
                            f"Uploaded file: {uploaded.name}", "Uploaded",
                            datetime.now().strftime("%d %b %Y, %I:%M %p"), "Upload"
                        ))
                    st.success("Uploaded image saved to this project's assets.")
                    st.rerun()

    st.warning(
        "Medical safety: AI-generated dermatology images are illustrative, not "
        "clinical evidence. Check anatomy, morphology, labels and treatment depictions "
        "before publishing. Do not upload identifiable patient images or records "
        "to a third-party service without appropriate authorization."
    )

# ==========================================
# VIDEO EDITOR
# ==========================================

elif selected_page == "Video Editor":
    st.title("🎞️ Video Editor")
    st.markdown("""
    - Voiceover placement
    - Visual timeline
    - Automatic subtitles
    - Background music
    - Video preview
    - MP4 export
    """)
    st.info("Video rendering and editing will be connected later.")

# ==========================================
# MY PROJECTS
# ==========================================

elif selected_page == "My Projects":
    st.title("📁 My Projects")
    refresh_projects()
    if not st.session_state.projects:
        st.info("You haven't created any projects yet.")
    else:
        for project in st.session_state.projects:
            with st.expander(f"{project['topic']} — Project #{project['id']}"):
                st.write(f"**Language:** {project['language']}")
                st.write(f"**Duration:** {project['duration']} minutes")
                st.write(f"**Platform:** {project['platform']}")
                st.write(f"**Style:** {project['style']}")
                st.write(f"**Audience:** {project['audience']}")
                st.write(f"**Created:** {project['created']}")
                if project.get("script"):
                    st.success("Script saved")
                if project.get("approved"):
                    st.info("Marked as reviewed by you")
                if st.button("Open in Script Studio", key=f"open_{project['id']}"):
                    load_project_into_editor(project)
                    st.session_state.navigation = "Script Studio"
                    st.rerun()
                if st.button("Delete Project", key=f"delete_{project['id']}"):
                    delete_project(project["id"])
                    if st.session_state.current_project_id == project["id"]:
                        st.session_state.current_project_id = None
                        st.session_state.generated_prompt = ""
                        st.session_state.script_text = ""
                        st.session_state.scene_text = ""
                        st.session_state.script_approved = False
                    refresh_projects()
                    st.rerun()

# ==========================================
# FOOTER
# ==========================================

st.divider()
st.markdown(
    "<p style='text-align:center;color:#9995aa;font-size:13px;'>"
    "DermaStudio · Educational dermatology content workspace"
    "</p>",
    unsafe_allow_html=True
)