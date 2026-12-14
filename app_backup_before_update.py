
import streamlit as st
import sqlite3
from datetime import datetime

# ==========================================
# DERMASTUDIO
# ==========================================

st.set_page_config(
    page_title="Dermatology Video Studio",
    page_icon="🧴",
    layout="wide",
    initial_sidebar_state="collapsed"
)

DB_NAME = "dermastudio.db"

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
        """, (
            prompt, script, scenes,
            int(approved), project_id
        ))

def delete_project(project_id):
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM projects WHERE id=?",
            (project_id,)
        )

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
    "navigation": "Dashboard"
}

for key, value in defaults.items():
    if key not in st.session_state:
        st.session_state[key] = value

def refresh_projects():
    st.session_state.projects = load_projects()

def load_project_into_editor(project):
    st.session_state.current_project_id = project["id"]
    st.session_state.current_topic = project["topic"]
    st.session_state.generated_prompt = project["prompt"]
    st.session_state.script_text = project["script"]
    st.session_state.scene_text = project["scenes"]
    st.session_state.script_approved = bool(project["approved"])

# ==========================================
# DESIGN
# ==========================================

st.markdown("""
<style>
.stApp {
    background: #f8f9fc;
    color: #25243a;
}
header[data-testid="stHeader"] {
    background: #f8f9fc;
}
.block-container {
    padding-top: 1.5rem;
    max-width: 1250px;
}
.hero {
    background: linear-gradient(120deg, #ffffff, #f0edff);
    border: 1px solid #e7e2ff;
    border-radius: 20px;
    padding: 28px;
    margin-bottom: 22px;
}
.hero h1 {
    color: #282344;
}
.metric-card {
    background: white;
    border: 1px solid #e9eaf1;
    border-radius: 15px;
    padding: 18px;
}
.metric-label {
    color: #85859a;
    font-size: 14px;
}
.metric-value {
    color: #292543;
    font-size: 26px;
    font-weight: 700;
}
.section-title {
    color: #292543;
    font-size: 22px;
    font-weight: 700;
    margin-top: 24px;
}
div.stButton > button {
    border-radius: 10px;
    background: #7257d9;
    color: white;
    border: 1px solid #7257d9;
    min-height: 42px;
    font-weight: 600;
}
div.stButton > button:hover {
    background: #5c43bd;
    color: white;
}
</style>
""", unsafe_allow_html=True)

# ==========================================
# HEADER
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
    "Dashboard",
    "Create Video",
    "Script Studio",
    "Voice Studio",
    "Visual Studio",
    "Video Editor",
    "My Projects"
]

selected_page = st.radio(
    "Navigation",
    pages,
    horizontal=True,
    label_visibility="collapsed",
    key="navigation"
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
            f"<div class='metric-card'><div class='metric-label'>"
            f"Total Projects</div><div class='metric-value'>"
            f"{len(st.session_state.projects)}</div></div>",
            unsafe_allow_html=True
        )

    with c2:
        st.markdown(
            "<div class='metric-card'><div class='metric-label'>"
            "Videos Exported</div><div class='metric-value'>0"
            "</div></div>",
            unsafe_allow_html=True
        )

    with c3:
        st.markdown(
            "<div class='metric-card'><div class='metric-label'>"
            "Workspace Status</div><div class='metric-value' "
            "style='font-size:20px;'>Ready to create</div></div>",
            unsafe_allow_html=True
        )

    st.markdown(
        "<div class='section-title'>Start something new</div>",
        unsafe_allow_html=True
    )

    if st.button("＋ Create a New Video", use_container_width=True):
        st.session_state.navigation = "Create Video"
        st.rerun()

    st.markdown(
        "<div class='section-title'>Recent projects</div>",
        unsafe_allow_html=True
    )

    if st.session_state.projects:
        for project in st.session_state.projects[:5]:
            st.write(
                f"📝 **{project['topic']}** — "
                f"{project['language']} — "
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

        topic = st.text_input(
            "Video topic",
            placeholder="Example: Understanding acne"
        )

        c1, c2 = st.columns(2)

        with c1:
            language = st.selectbox(
                "Video language",
                ["English", "Hindi", "Hinglish"]
            )

            duration = st.selectbox(
                "Video duration (minutes)",
                [1, 2, 3, 5, 8, 10],
                index=2
            )

        with c2:
            platform = st.selectbox(
                "Platform",
                ["Instagram Reels", "YouTube Shorts", "YouTube"]
            )

            style = st.selectbox(
                "Content style",
                [
                    "Educational",
                    "Myth vs Fact",
                    "Explainer",
                    "Tips and Advice",
                    "Storytelling"
                ]
            )

        audience = st.selectbox(
            "Target audience",
            [
                "General public",
                "Patients",
                "Medical students",
                "Healthcare professionals"
            ]
        )

        submitted = st.form_submit_button(
            "Create Project",
            use_container_width=True
        )

        if submitted:

            if not topic.strip():
                st.error("Please enter a video topic.")

            else:

                project = {
                    "topic": topic.strip(),
                    "language": language,
                    "duration": duration,
                    "platform": platform,
                    "style": style,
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

                st.success("Your project has been saved permanently!")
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

    st.write(
        "Plan, generate, edit and organise your dermatology video script."
    )

    projects = st.session_state.projects

    if not projects:

        st.warning(
            "Create a video project first before using Script Studio."
        )

    else:

        st.markdown("### 1. Select your project")

        project_map = {
            f"{p['topic']} (Project #{p['id']})": p
            for p in projects
        }

        labels = list(project_map.keys())

        current_label = next(
            (
                label for label, p in project_map.items()
                if p["id"] == st.session_state.current_project_id
            ),
            labels[0]
        )

        selected_label = st.selectbox(
            "Choose a project",
            labels,
            index=labels.index(current_label)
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
            "Copy the prompt into Claude Free, then paste its response "
            "into the editor below."
        )

        language = st.selectbox(
            "Script language",
            ["English", "Hindi", "Hinglish"],
            key="script_language"
        )

        tone = st.selectbox(
            "Narration tone",
            [
                "Friendly and conversational",
                "Professional and authoritative",
                "Simple and beginner-friendly",
                "Engaging and storytelling"
            ],
            key="script_tone"
        )

        if st.button(
            "✨ Generate Script Prompt",
            use_container_width=True
        ):

            prompt = f"""
You are an experienced medical science communicator
creating an educational dermatology video.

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

PART 4: Scene-by-scene breakdown with:
- Duration
- Voiceover
- Suggested visuals
- On-screen text
- Subtitle emphasis

PART 5: Medical fact-check table.

PART 6: Genuine references only.
Never fabricate citations or DOI numbers.

PART 7: Final production checklist.

The script must be reviewed by a qualified clinician
before publication.
"""

            st.session_state.generated_prompt = prompt
            st.session_state.script_language = language
            st.session_state.script_approved = False

            update_project(
                project["id"],
                prompt,
                st.session_state.script_text,
                st.session_state.scene_text,
                False
            )

            st.success("Your AI prompt is ready and saved!")

        if st.session_state.generated_prompt:

            st.markdown("### Your generated prompt")

            st.text_area(
                "AI prompt",
                key="generated_prompt_editor",
                value=st.session_state.generated_prompt,
                height=280
            )

            if st.button("Update prompt from editor"):
                st.session_state.generated_prompt = (
                    st.session_state.generated_prompt_editor
                )

                update_project(
                    project["id"],
                    st.session_state.generated_prompt,
                    st.session_state.script_text,
                    st.session_state.scene_text,
                    st.session_state.script_approved
                )

                st.success("Prompt updated!")

            st.download_button(
                "⬇️ Download AI prompt",
                data=st.session_state.generated_prompt,
                file_name="dermastudio_script_prompt.txt",
                mime="text/plain",
                use_container_width=True
            )

            st.info(
                "Open Claude Free, paste the prompt, generate your script, "
                "and return here."
            )

        st.divider()

        # SCRIPT EDITOR

        st.markdown("### 3. Script editor")

        script = st.text_area(
            "Video narration and script",
            key="script_text",
            height=350,
            placeholder="Paste your generated script here..."
        )

        word_count = len(script.split()) if script.strip() else 0

        st.caption(f"Word count: {word_count}")

        if script.strip():

            st.download_button(
                "⬇️ Download script",
                data=script,
                file_name="dermastudio_video_script.txt",
                mime="text/plain",
                use_container_width=True
            )

        # SCENE PLANNER

        st.divider()

        st.markdown("### 4. Scene planner")

        scenes = st.text_area(
            "Scene breakdown",
            key="scene_text",
            height=300,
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
                "⬇️ Download scene plan",
                data=scenes,
                file_name="dermastudio_scene_plan.txt",
                mime="text/plain",
                use_container_width=True
            )

        # SAVE ALL

        st.divider()

        if st.button(
            "💾 Save All Changes",
            use_container_width=True
        ):

            update_project(
                project["id"],
                st.session_state.generated_prompt,
                script,
                scenes,
                st.session_state.script_approved
            )

            st.success("Your prompt, script and scene plan are saved!")

        # APPROVAL

        st.divider()

        st.markdown("### 5. Medical review")

        if st.button("Mark script as reviewed and approved"):

            if not script.strip():

                st.warning("Please enter a script first.")

            else:

                st.session_state.script_approved = True

                update_project(
                    project["id"],
                    st.session_state.generated_prompt,
                    script,
                    scenes,
                    True
                )

                st.success("Marked as reviewed by you.")

        if st.session_state.script_approved:

            st.success("This project is marked as reviewed by you.")

        st.warning(
            "AI-generated medical content is not automatically accurate. "
            "Verify clinical claims and references, and obtain appropriate "
            "clinician review before publication. Do not include identifiable "
            "patient information."
        )

# ==========================================
# VOICE STUDIO
# ==========================================

elif selected_page == "Voice Studio":

    st.title("🎙️ Voice Studio")

    st.selectbox(
        "Narration language",
        ["English", "Hindi", "Hinglish"]
    )

    st.selectbox(
        "Narration style",
        ["Friendly", "Professional", "Calm", "Energetic"]
    )

    st.info("Free text-to-speech integration will be added later.")

# ==========================================
# VISUAL STUDIO
# ==========================================

elif selected_page == "Visual Studio":

    st.title("🖼️ Visual Studio")

    st.selectbox(
        "Choose visual type",
        [
            "Medical illustrations",
            "Skincare product visuals",
            "Clinical diagrams",
            "Stock footage",
            "Text-based animations"
        ]
    )

    st.info("Visual search and media management will be added later.")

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

            with st.expander(
                f"{project['topic']} — Project #{project['id']}"
            ):

                st.write(f"**Language:** {project['language']}")
                st.write(f"**Duration:** {project['duration']} minutes")
                st.write(f"**Platform:** {project['platform']}")
                st.write(f"**Style:** {project['style']}")
                st.write(f"**Audience:** {project['audience']}")
                st.write(f"**Created:** {project['created']}")

                if project["script"]:
                    st.success("Script saved")

                if project["approved"]:
                    st.info("Marked as reviewed by you")

                if st.button(
                    "Open in Script Studio",
                    key=f"open_{project['id']}"
                ):

                    load_project_into_editor(project)
                    st.session_state.navigation = "Script Studio"
                    st.rerun()

                if st.button(
                    "Delete Project",
                    key=f"delete_{project['id']}"
                ):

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
