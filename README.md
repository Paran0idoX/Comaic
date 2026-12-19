<p align="center">
  <img src="./frontend/src/assets/logo/logo-wordmark.svg" alt="Comaic" width="320" />
</p>

English | [简体中文](./README.zh-CN.md)

Comaic is a local-first AI comic generation workspace. It turns the workflow “story outline -> page scripts -> confirmed visual settings -> three ImageSpec prompt forms -> image provider -> manual image selection” into an operable MVP pipeline for experimenting with AI-assisted comic creation.

The current version is not designed to automate every creative decision. Instead, each key artifact remains reviewable and editable. Project data is independent of concrete image models: every page is compiled into tag, natural-language, and hybrid prompts, while checkpoints, LoRAs, and sampling settings remain inside the generation tool.

## Features

- Project management: create, edit, and delete comic projects from the global top bar.
- Outline workspace (`/outline`): run multi-turn conversations with the Outline Agent or directly write/edit outline versions, manage project-level character baselines with manual CRUD, and trigger explicit background character extraction with per-field Diff review before applying.
- Page scripts (`/scripts`): two-step workflow for multiple scripts per project — Step 1 creates and manually edits section plans, project scenes, character looks, and per-page beats before confirming; Step 2 writes and reviews page scripts (full, selected sections, or single page) with manual edit protection and `plan_outdated` tracking.
- Visual Settings (`/visual-settings`): manage appearances, outfits, scenes, and props separately for each drawing of a script, prepare visual summaries in batch in the background, and generate or upload categorized original reference images.
- Image Preparation (`/image-specs`): manage ShotPlanner/negative presets, prepare the chosen prompt format for an explicit list of pages, and manually fine-tune per-page prompts and reference images with overwrite protection and one-click reset.
- Image generation (`/image-generation`): configure ComfyUI or OpenAI Images-compatible tools by prompt type, generate page candidates in the background, and run optional ViStoryBench consistency evaluation.
- Resilient background tasks: closing, refreshing, or switching pages never interrupts running tasks; progress replays automatically via `/api/jobs` and the top-bar Background Tasks drawer.
- Manual selection: choose the final image for each page.
- Multilingual UI & AI output language: Chinese and English UI with a global default AI output language (Follow UI / Chinese / English) and per-run overrides across all AI text-generation workflows.

### Reading and revising a project

Search the full conversation, navigate the outline by heading, and compare two drafts. Character details and version history stay next to the complete outline. Optional notes stay in this browser, scoped to the conversation, and are never sent to the model.

In **Decisions**, quote a conversation message and mark the idea as accepted, undecided, or discarded. The assistant receives accepted decisions as constraints. Confirming an outline saves those decisions and the optional target length with the draft.

Every script starts with drawing A. Use the version menu in Visual Settings, Image Preparation or Image Generation to create another drawing. Type a style description or leave it empty. The new drawing copies appearances, outfits and scenes. References, prompts, candidates and final selections start empty. In Visual Settings you can bring approved references into another drawing for review.

A shared script edit preserves the previous choices for each drawing. Review the script once, compare prompt suggestions with manual edits, and confirm the text and references to keep. In the strip reader you can jump to a page, check dialogue and preview unfinished pages without finalizing them. Rework notes belong to individual pages in the current drawing.

By default, Comaic uses `data/comaic.sqlite3` for projects, `data/outline_agent_memory.sqlite3` for conversation checkpoints, and `data/objects/` for images. Startup reuses the current database and creates a new one only if it is missing. Older data is never imported automatically.

The script dialog suggests a page count when the confirmed outline specifies one clearly. Compare adjacent beats before confirming a plan. Written and approved pages have separate counts. After editing a script, review that page before refreshing its prompts.

In consistency evaluation, choose **Book across batches** to inspect the selected artwork from the current drawing. You can include the latest candidates for unfinished pages. Review the thumbnails before starting. Adopting the results requires confirmation and stops if any selection changed after the evaluation started.

## Tech Stack

- Backend: Python, FastAPI, LangChain, SQLAlchemy, Alembic, SQLite, SSE
- LLM: LangChain Providers or OpenAI-compatible API
- Frontend: Vue 3, Vite, Element Plus, vue-i18n
- Image generation: local ComfyUI or an OpenAI Images-compatible API

## Project Structure

```text
Comaic/
├── backend/      # FastAPI + LangChain + SQLAlchemy
├── frontend/     # Vue 3 + Vite + Element Plus
├── data/         # Local SQLite database, object store (data/objects/), and temp work dir (data/work/)
├── workflows/    # Optional local workflow_api.json backups
├── start.ps1     # Recommended Windows PowerShell entry point
├── start.py      # Cross-platform launcher with backend reload and Vite HMR
├── start.sh      # Bash launcher kept for shell-based development
├── README.md
├── README.zh-CN.md
├── AGENTS.md
└── .gitignore
```

## Requirements

- Python 3.12
- Node.js 20.19+ or 22.12+
- npm
- Conda, with the recommended environment name `comaic`
- Optional local ComfyUI, default URL: `http://127.0.0.1:8188`
- A model provider API key configured in the Settings page

## Quick Start

### 1. Clone the repository

```bash
git clone --recurse-submodules <your-repo-url> Comaic
cd Comaic
```

For an existing working tree, initialize the pinned ViStoryBench submodule with:

```bash
git submodule update --init --recursive
```

### 2. Create and activate the Python environment

```bash
conda create -n comaic python=3.12
conda activate comaic
```

### 3. Install backend dependencies

```bash
pip install -r backend/requirements.txt
```

### 4. Install the ViStoryBench consistency runtime

Consistency evaluation is optional and reuses the `comaic` environment. To run it, install the CUDA build validated by this project, then the metric dependencies, and explicitly materialize the pinned weights. These dependencies are not required to generate or select images:

```bash
pip install torch==2.9.1 torchvision==0.24.1 --index-url https://download.pytorch.org/whl/cu130
pip install -r backend/requirements-vistorybench.txt
python -m backend.evaluation.setup_runtime --download
```

The last command verifies the pinned ViStoryBench source commit and SHA-256 hashes of all core weights, then prints `ready: true`. Weights default to the ignored `data/models/vistorybench/` directory. Evaluation only reads local files and never downloads models implicitly. If the CUDA 12/cuDNN 9 ONNX libraries are unavailable, ArcFace explicitly falls back to CPU while the PyTorch metrics continue to use CUDA; Settings reports the actual provider.

To inspect an existing installation without downloading anything:

```bash
python -m backend.evaluation.setup_runtime
```

### 5. Install frontend dependencies

```bash
cd frontend
npm install
cd ..
```

### 6. Configure environment variables

Create a local `.env` from the example file:

```bash
cp backend/.env.example .env
```

Edit `.env`:

```env
DEEPSEEK_MODEL=deepseek-v4-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1

DATABASE_URL=sqlite:///data/comaic.sqlite3
# CHECKPOINT_DATABASE_URL=sqlite:///data/outline_agent_memory.sqlite3
STORAGE_BACKEND=local
STORAGE_LOCAL_ROOT=data/objects
WORK_DIR=data/work
JOB_LANE_LLM_CONCURRENCY=2
JOB_LANE_RENDER_CONCURRENCY=1
JOB_LANE_EVAL_CONCURRENCY=1
COMFYUI_BASE_URL=http://127.0.0.1:8188

VISTORYBENCH_ROOT=third_party/vistorybench
VISTORYBENCH_PRETRAIN_PATH=data/models/vistorybench
CONSISTENCY_COMFYUI_WAIT_TIMEOUT=1800
```

Do not commit your real `.env` file. On first startup, Comaic uses `.env` only to initialize the default model name/config shell. API keys are not read from environment variables; configure them in the top-right “Settings” page. New Agent calls use the active SQLite configuration and its default model.

### 7. Optional: start ComfyUI

When using the `comfyui` provider, start your local ComfyUI server and make sure it is reachable in a browser:

```text
http://127.0.0.1:8188
```

### 8. Start Comaic

The launcher starts both services in one terminal, restarts the backend when backend source or
prompt files change, and keeps Vite frontend HMR. On Windows, use the PowerShell entry point:

```powershell
.\start.ps1
```

On other platforms, or when invoking Python directly:

```bash
python start.py
```

Default URLs:

- Frontend: http://127.0.0.1:5173
- Backend: http://127.0.0.1:8000
- Backend health check: http://127.0.0.1:8000/health

You can also start them separately:

```bash
uvicorn backend.main:app --reload
```

```bash
cd frontend
npm run dev
```

## User Flow

### 1. Create a project

Choose “New Project” in the global project selector at the top. Workspaces share the current project; select script and image batches within their workspace.

A project is the creative container. Outlines, scripts, confirmed visual settings, ImageSpecs, and image generation tasks are associated with it, but the project is not bound to a concrete image model.

### 1.1 Configure the model

Click the top-right “Settings” button:

1. Choose a LangChain Provider, or choose OpenAI Compatible and enter its API Base URL.
2. Enter one or more model names.
3. Enter the API key.
4. Optionally click “Test Connection”.
5. Choose the default model and click “Save Settings”.
6. If you have multiple API configurations, click “Use This Config” to switch the active one.

This local MVP echoes saved API keys in the Settings page. Keys are stored in the local SQLite database, so do not commit the `data/` directory.

### 2. Generate an outline

Open the “Story Outline”:

1. Select a project.
2. Chat with the Outline Agent or write/edit the Markdown outline directly on the right; AI updates create a new outline version without overwriting your character baselines.
3. Add or edit project characters manually, or click “Extract from Outline” to run background extraction and review/edit the per-field Diff before applying.
4. Click “Confirm Outline” to mark the active outline version ready for script planning.

Only confirmed outline versions can be used to create scripts. Project-level character baselines store stable identity traits; hairstyle, clothing, accessories, and colors act as defaults that script sections can refine.

### 3. Plan sections and write page scripts

Open the “Page Scripts” page:

1. Select a project and create (or select) a comic script under a confirmed outline version.
2. **Step 1 (Section Plan)**: Generate a draft plan with AI or build/edit sections manually (linked project scenes, section character looks, and per-page beats), then click **Confirm Plan** to lock the structure and derive outfit drafts.
3. **Step 2 (Page Scripts)**: Write and review all unfinished/unpassed pages, selected sections, or a single page. Unlocking and updating the plan marks affected pages as `plan_outdated` so you can selectively rewrite them.

The system first creates story pacing sections, then generates page scripts section by section. Page scripts currently use structured fields:

- Summary
- Characters
- Clothing
- Scene
- Composition
- Character action
- Dialogue

During script generation, each section refines character state for that section, such as current clothing, hairstyle, emotion, physical state, and temporary changes. Saving those settings also creates and binds draft Visual Settings outfits and scene settings; identical content is reused, and resumed generation never replaces a manual selection. ImageSpec compilation combines the outline character baseline, section-level details, the Visual Settings, and the page script.

Image preparation reads each page's bound character baseline, current outfit and scene directly. Fixed appearance and the same outfit reuse the same descriptions across pages; actions, expressions and local changes come from that page's script. Write persistent story details, such as a wet or damaged coat, explicitly on every affected page.

After generation, you can view, edit, clear, or delete page scripts. Manual edits are protected (`script_source=manual`) so resumed generation only reviews them and never overwrites edited text. Batch and single-page generation run in the background, can be paused at any time, and keep running if you close or switch pages.

### 4. Maintain confirmed visual settings and compile ImageSpecs

First use “Visual Settings” (`/visual-settings`) to review outfit and scene drafts derived from page scripts, then prepare references for characters, scenes and objects. Each image is stored as an independent original through `ObjectStore`; the application does not build reference collages. Character references have face, full-body front, side and back categories. Scene and object entries have their own name and description, and a script scene can be bound to a scene entry. These categories are defined in code and can be extended later.

The script list shows linked character and scene names. Details show character identity, current section outfits, the scene catalog entry, and page conditions: time of day, weather, lighting and atmosphere. Editing can select characters locked in the current section and a scene locked in the current batch. Text, bindings and conditions save together without rewriting text, then require review through the existing action. New manual pages must select a scene; an empty character selection is valid.

New scenes describe fixed places: architecture, layout, materials, permanent furnishings and intrinsic colors. Daytime and nighttime pages share one location and its references; each page stores its own conditions for all three prompt forms. Planning reuses neutral catalog entries through explicit keys. Existing day/night entries are not merged, and legacy pages inherit old conditions until their own conditions are saved. Editing bindings or conditions invalidates only that page's preparation and marks its previous choice for review while keeping all candidates. Frozen batches use their original snapshots.

Confirming a reference is a single choice per subject, purpose and applicability scope. Confirming another image returns the previous image to draft candidates; reconfirming generated originals reuses their saved asset. Character views are independent, with body views also scoped to an outfit. New scene uploads, generation, batch generation and Quick Image Selection use the catalog entry directly, without an applicability selector. Scene references show fixed architecture and materials without consuming page weather, time, lighting or temporary object states. Legacy generic and version-specific scopes remain readable; props use their catalog entry.

Choose a reference category to generate or upload an image, preview it, and confirm that it can be used. Character images carry their character and purpose; body references can also be associated with a clothing version. You do not need all four character views or a separate clothing image. “Full Details” shows the complete setting. Editing from a current section character or scene offers “Save and Apply”: create an approved version and bind it to the named target in one action, or choose “Save Draft Only”. Copies opened from the library still default to drafts. Other sections and historical versions remain unchanged.

Reference prompts now use `source settings → cached visual summary → per-view compilation → manual review → frozen generation`. First preparation uses the active language model in the chosen output language (Chinese or English); view, tool and size changes reuse cached summaries for the same language. The Visual Summary panel lets you edit extracted visual facts and choose one appearance from alternatives. Source, output language or format changes invalidate the cache; revision conflicts require preparing again. Single and batch task creation, running and continuation use frozen summaries and edited prompts without language-model calls. Preparation failures preserve edits and block submission. No new style source is applied.

Reference images are optional. Missing character, scene or visible-object references produce warnings and generation keeps the shared text settings. There is no Relaxed/Strict selector. Files that will actually be sent must be readable and unchanged; invalid files or tool configurations block submission before any upload.

After scripts are complete, open Image Preparation to select the output language and prepare prompts, then open Comic Images to generate images. Generation consumes existing prompts and requires missing or stale prompts to be prepared explicitly:

1. Select a project and a completed script task.
2. Maintain ShotPlanner and Negative Prompt presets when needed.
   Final comic prompt language follows the global AI output language setting by default and can be overridden per run (Follow UI / Chinese / English) in Image Preparation. The resolved language (`zh` or `en`) is frozen for ShotPlanner, bilingual compilation templates, and once-per-page component conversion shared by all three formats. Source scripts and settings remain unchanged. After changing language, run preparation again; frozen batches retain their original prompts.
3. Explicitly prepare the page prompts and review any missing-reference warnings.
4. Review the tag, natural-language, and hybrid tabs for each page.

All three ImageSpecs share one ShotPlan and one ordered reference plan. The ShotPlanner identifies the visible framing, viewing direction, background and catalog objects; deterministic rules choose the approved images without another visual-AI call. Face requests use `face / full-body`; half-body, full-body and unknown framing use `full-body / face`; side uses `side / full-body / face`; back uses `back / full-body / side / face`. Half-body remains a shot framing, with no new independent half-body reference assets. Within one category, the latest confirmed version is preferred. Body images explicitly associated with a different clothing version are excluded; images without a clothing association provide identity and viewpoint, while the page's confirmed clothing still governs appearance. Back views do not receive a face-detail auxiliary image.

The plan lists all character primary images first, ordered by ShotPlan depth and character key, followed by character auxiliaries, the visible scene, and visible catalog objects. New scenes use the bound entry's generic image for fixed space, with actual environment conditions supplied by the page. Legacy scene-version images take precedence over generic images; references for another version or a different entry are excluded. Each image explains its owner, purpose and selection or omission reason. Hybrid keeps both prompt components and combines positive and negative prompts as “natural language + newline + tags.” A page becomes `spec_ready` only after all three forms compile successfully. Reference approval, withdrawal, replacement or ownership changes make existing preparation stale and require a new compilation.

### 5. Configure an image generation tool

Open Settings → Image Tools to create or edit a tool preset. Reference-image generation, including batch generation, and Comic Images only select existing tools. Every tool selects both a Provider and the prompt type it consumes:

- `comfyui`: paste ComfyUI API workflow JSON and use restricted bindings for positive prompt, negative prompt, seed, and optional reference conditions. The checkpoint, LoRA, sampler, and scheduler stay inside the workflow.
- `openai_images_compatible`: configure the compatible API URL, endpoint, key, model, and response format. The concrete model belongs only to this tool and never changes project or ImageSpec data.

Comaic does not infer model or sampling configuration from a workflow. A ComfyUI tool must bind `prompt.positive`; the configured nodes, bindings and actual image inputs are validated before submission. Unsupported optional seed or negative-prompt inputs are reported as warnings.

Tools declare their maximum reference-image count, prompt labels (`image N`, `Picture N` or `[N]`), and whether an explicit editing canvas is required. ComfyUI uses ordered `reference_slots`, each with its own image-loader input and explicit consumer inputs to disconnect when that slot is empty. An image API can use multipart original-file arrays or JSON data-URL arrays, with a configured editing endpoint and image field. Images are sent individually in the same numbered order used by the final prompt. Tool limits keep each visible object's primary image before optional auxiliaries and report omitted references. Inputs explicitly selected for a separate reference-image task must still fit and be sent in full. Legacy presets remain readable, but must declare the transport or slot configuration to use reference images.

### 6. Generate images

Open the “Comic Images” page:

1. Select a project.
2. Select a completed script task.
3. Select a generation tool and candidate count per page.
4. Search for a single page number to try one page. For batches, check pages, use all matches, fill pages without candidates, or explicitly select the entire book. Review page numbers and image counts before confirming. If the inputs change, review the updated scope again.
5. Complete Image Preparation first, then generate images. Polling and seed controls remain in advanced settings.

Compare candidates side by side and choose the final image yourself. Undo the last selection in this view. The book reader remembers the page in this browser and can show dialogue or temporarily display an unselected candidate. Temporary previews never count as final images.

Before generation, the backend calculates each page's source hash from its live script, characters, outfits, scene and references, and rejects missing or stale prompts before uploading or submitting any image request. Prepare changed pages explicitly; character and scene changes affect pages that reference those settings. The three prompt forms still share one ShotPlan, and generation uses the form required by the tool. Existing preparation retains its chosen prompt presets. Seeds follow the selected per-page or shared-candidate strategy; the shared strategy reuses one seed for the same candidate index across pages. Results from either provider are normalized and persisted via the configured `ObjectStore` (local default: `data/objects/`).

All pages are checked locally before the first upload or generation request. The batch freezes its page IDs, ImageSpecs, ordered transmitted images, numbered prompt, tool parameters and seeds. Continuing that batch uses the saved inputs even if the reference library, tool settings or prompt compiler have changed; it still verifies that the frozen original files are available and unchanged. API keys are read from the current local configuration and are not stored in this snapshot. Historical mode fields remain readable, and old frozen batches retain their original parameters. Unstarted ImageSpecs from the old pipeline must be prepared again. Historical batches without a frozen input snapshot cannot reconstruct a known reference order.

Pages with candidates but no selected final image do not count as missing. Redrawing selected pages appends candidates while preserving previous images and selections for manual comparison. Pausing image generation only stops submitting subsequent pages; it does not interrupt the currently submitted ComfyUI task.

### 7. Select final images

After candidate images are generated, inspect thumbnails in the “Comic Images” page and select one final image for each page.

### 8. Run optional consistency evaluation

Evaluation is an optional comparison step and does not limit generation or final-image selection. To evaluate, classify outline characters as `realistic human`, `stylized human`, or `non-human` and add approved, locally readable identity references. Face, full-body and side images can form the immutable identity baseline; face encoding still needs a detectable face. Back images are excluded from face-identity evaluation. Select a successfully completed batch with a complete candidate set and start evaluation. One track is one candidate index across every script page in that batch; historical batches are not mixed or auto-selected. Missing evaluation inputs or runtime failures affect evaluation only.

ViStoryBench compares six metrics against advisory benchmarks. A track meets the benchmarks when every applicable metric does; the result never gates selection. Benchmarks are editable in Settings and every task stores an immutable snapshot:

- `CIDS cross`: character identity consistency against identity references; higher is better.
- `CIDS self`: consistency of the same character across pages; higher is better. It is N/A when the script has no repeated character.
- `CSD cross`: visual-style consistency of each generated page against the eligible approved identity references for its on-stage characters; higher is better.
- `CSD self`: style consistency across the story; higher is better. It is N/A for a one-page story.
- `OCCM`: matching expected and detected character counts (0–100); higher is better.
- `Copy-paste`: character reuse tendency against references; lower is better. It does not locate copied regions across pages.

You can select images per page without evaluation, or manually adopt an entire evaluated track regardless of its scores. Bulk adoption still checks that the evaluation inputs have not changed. The legacy completion endpoint only checks whether every page has a final selection and does not require evaluation. If ComfyUI is busy, evaluation waits for an idle queue and then asks it to unload models/free VRAM; it never interrupts active generation. `CONSISTENCY_COMFYUI_WAIT_TIMEOUT` controls the maximum wait.

## ComfyUI Workflow Notes

Comaic does not ship with a fixed ComfyUI workflow, and it does not manage checkpoints, LoRAs, samplers, or model licenses at project level. You maintain your own workflow presets in the UI.

Recommended workflow:

1. Build a text-to-image workflow in ComfyUI.
2. Export the API workflow JSON.
3. Add a workflow preset in Settings → Image Tools.
4. Drag in the JSON file or paste the JSON content.
5. Confirm bindings for `prompt.positive`, optional `prompt.negative`, and `render.seed`.
6. Save the preset and use it for image generation.

If the workflow contains multiple `CLIPTextEncode` or sampler nodes, the frontend tries to choose the most likely positive prompt and seed nodes, but you should still check the selected nodes manually.

## Common Commands

Backend import and table creation check:

```bash
python -c "from backend.db.session import init_db; init_db(); print('db ready')"
```

Frontend type check:

```bash
cd frontend
npm run type-check
```

Frontend build:

```bash
cd frontend
npm run build
```

Backend message catalog maintenance:

```bash
pybabel extract -F backend/babel.cfg -o backend/locales/messages.pot backend
pybabel update -i backend/locales/messages.pot -d backend/locales
pybabel compile -d backend/locales
```

Frontend UI text and progress timeline text are managed by `vue-i18n`. Backend business errors return a stable `code` plus a localized `message`. Frontend requests automatically include the current UI language.

## Local Data & Storage

- Database defaults to `data/comaic.sqlite3` (`DATABASE_URL` also supports PostgreSQL with `backend/requirements-optional.txt`)
- Persisted images and visual assets default to `data/objects/` via `ObjectStore` (`STORAGE_BACKEND=local`, served at `/api/objects/{id}/content`; run `python -m backend.storage.gc --dry-run` to inspect unreferenced blobs)
- Temporary subprocess work directories default to `data/work/` (`WORK_DIR`)
- `.env`, `data/`, `outputs/`, `frontend/node_modules/`, and `frontend/dist/` should not be committed to Git

**Resetting the development database erases projects, settings, and conversation history.** This release uses the single Alembic baseline `0001_initial`. To reset the default SQLite database, stop the backend and confirm you can discard the data. Delete `data/comaic.sqlite3`, `data/outline_agent_memory.sqlite3`, and their corresponding `-wal` and `-shm` files. Keep the model and image directories. Run `python start.py` to create a fresh database. If you configured custom database paths, check your local settings first.

Time fields are stored as UTC ISO8601 strings with `+00:00` and displayed in the browser’s local timezone.

## FAQ

### What is the relationship between frontend port 5173 and backend port 8000?

Vite runs the frontend on `5173` by default, and FastAPI runs the backend on `8000` by default. The frontend uses the Vite proxy to forward `/api` requests to the backend.

### When do I need to start ComfyUI first?

Only tools using the `comfyui` Provider require it. OpenAI Images-compatible tools do not depend on local ComfyUI.

### What if the workflow JSON upload does not detect the positive prompt node?

Make sure the file is a ComfyUI API workflow JSON file, then fill in the positive prompt node/input manually or edit the `prompt.positive` binding directly. The common input name is `text`.

### Does image generation overwrite old candidate images?

No. Image generation appends new candidates and keeps old images for comparison and manual selection.

### Does pausing image generation interrupt the current ComfyUI task?

No. Pause only stops later pages from being submitted to ComfyUI. The current submitted page continues to completion and its result is saved.

### DeepSeek reports an API key error. What should I check?

Open the Settings page and confirm the active DeepSeek configuration has an API key saved.

Do not write a real key into source code or commit it to Git.

## Development Status

Comaic is currently an MVP. The core pipeline works, and there is plenty of room to extend it:

- More reliable task recovery and progress reconnection
- Better migration rollback and backup tooling
- Richer ComfyUI workflow parameter injection
- Resume support for image generation
- Permissions, project export, and deployment improvements

You are welcome to use this project as a base for further experiments in AI-assisted comic creation.

### Workspace UX validation without generation services

From `frontend/`, run `node --test tests/*.test.cjs` for stream isolation, exact task navigation, refreshed background status and preparation requirements. Run `python -B frontend/tests/mock_workspace_api.py --port 8000` from the repository root alongside the frontend development server for 1280×720, 1440×900 and narrow-screen checks. The mock uses in-memory fixtures and simulated reference-image tasks, never calls real generation services or reads the real database, and discards uploads and edits on exit. Main actions stay near the top and technical settings are collapsed. Background Tasks refreshes when opened and shows update times; legacy records without locators open their project task list.

Settings now includes a collapsible System Prompts tree: API configuration → model → global SystemPrompt, plus outline, script, and Shot task prompts. Each prompt supports editing, saving, viewing its Markdown default, and restoring it. A shared request boundary combines the global and task prompts once without adding them to conversation memory; saving an empty global prompt disables injection. Overrides live in SQLite, default Markdown files remain unchanged, and new Agent/model instances pick up updates. Existing Shot presets remain compatible; the settings override takes precedence, and restoring the default also resets the legacy default Shot preset to Markdown content.

### Jev script screening

Script generation and review have independent section slots, each using Settings → Generation Settings → Script generation and review concurrency (default 10, range 1–20; existing saved values are preserved). A section releases its generation slot after all drafts are written, then waits for a review slot; revisions acquire generation slots again. Writing remains sequential within each section. Existing-script review also runs sections concurrently without rewriting text. Settings are read once per run.

Settings → API Settings includes an independent Jev decision service (official `langchain-typesafe==0.0.1a3`, default `https://api.typesafe.ai`, model `jev-1.13.0`). Its async `TypeSafeClassifier` consumes the existing Choice/Noul/Score questions and preserves strict answer validation, a ten-second total deadline and at most one retry. Save its connection and key there, then enable script supervision and set the automatic pass threshold under Settings → Script review rules. Each section saves only its own fields. New and migrated databases start disabled; empty key input preserves the saved key, while clearing it also disables screening. Testing uses the current form without saving it or changing the active chat model.

Each page receives one independent Jev request per enabled rule (eight by default), with up to 50 calls shared across the run. Only complete `pass` answers whose individual pass probabilities meet the default `0.98` threshold bypass the LLM. Other pages, unavailable service, incomplete context and invalid responses immediately fall back to individual page reviews, with up to 150 LLM reviews shared across the run. Each LLM call retains the complete outline, section plan and visual definitions but reads only its target page's script. Passed results are saved immediately and reused within the run while their normalized inputs, rules and prompts remain unchanged. Revisions only recheck failed or affected pages; no review cache is persisted. Configurations and prompts are frozen when supervisors are created; the fallback chat model is initialized only if needed. The threshold (range `0–1`) controls routing and is not a measured accuracy guarantee.

Run `node frontend/tests/e2e/jev.cjs` after building into `.codex-artifacts/jev-frontend-build` for the isolated browser/API/SQLite regression (see the E2E README). To explicitly measure real Chinese synthetic samples with the key already saved in local SQLite, run `python -m backend.tests.run_jev_live_evaluation --report .codex-artifacts/jev-live-report.json`. This optional command makes real API calls; normal automated tests use mocked decisions. The report records false blocks, invalid pages automatically passed, fallback ratio, model, probabilities, usage and elapsed time, without storing story text or keys.

### LangChain and LangSmith tracing

Install `backend/requirements.txt` to include the TypeSafe integration, compatible LangChain Core and LangSmith. Tracing is optional and disabled in `backend/.env.example`. Enable it in your ignored local `.env`, then restart the backend:

```env
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=your-langsmith-api-key
LANGSMITH_PROJECT=comaic
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
# LANGSMITH_WORKSPACE_ID=your-workspace-id
```

Use your workspace's regional endpoint if needed. Jev keys still come exclusively from SQLite API settings; LangSmith's key is separate.

A script review trace groups `script_supervisor.review_section` → `script_supervisor.review_page` → `jev.evaluate` → `TypeSafeClassifier`. Each independent classifier call carries page/section/rule metadata, model and token usage. Necessary LLM fallback stays beneath the same page. Connection tests also trace `jev.evaluate`; callbacks, tags and metadata can be supplied through `JevClient.evaluate(..., config=...)`. Agent objects, database callbacks and Jev credentials are excluded from trace inputs.

Enabling tracing sends story/script inputs and decision outputs to your LangSmith project. Keep keys and local trace exports out of Git; disable tracing when uploads are unwanted. Automated tests use mocked transports and local trace trees.

See the official [TypeSafe integration](https://docs.langchain.com/oss/python/integrations/providers/typesafe) and [LangSmith tracing guide](https://docs.langchain.com/langsmith/trace-with-langchain).

### Configurable script review rules

Settings → Script review rules manages the global standards shared by Writer, Jev and the LLM supervisor. Edit criteria and allowed/violation examples, toggle any built-in rule, or add and delete custom rules. Select each rule's Jev context from story, actual bindings and section definitions; the full page is mandatory. Custom rules start with all categories. Restoring defaults resets text and context selections while preserving the toggle. Legacy stored rules use full context, and omitted fields in older PUT requests preserve existing selections. Supervisor system prompts control role, review method and output; the rule list controls judgment criteria.

Context selections affect only Jev; Writer and the fallback LLM retain full context. Each independent Choice request contains one rule with the user's exact criteria and examples in structured options, and deduplicated selected facts. Baselines and current character appearances are separate. Missing context, invalid responses and inputs above the conservative 32,000 UTF-8 byte guard fall back without truncation. Canceling closes running and queued calls.

All workers in one run share an immutable rule snapshot. Changes affect new runs; resuming loads the current rules, while previously passed pages remain unchanged. Disabling every rule skips semantic supervision and records structural validation as the review source. Script generation still uses Writer and the existing structural checks.

Enabled rules provide the semantic standards for both generation and review. Writer's default prompt and field descriptions retain the output structure, page numbers and locked references. Saved custom Writer prompts remain unchanged; the runtime removes only exact matches for known legacy default rule lines. Fixed identity, section appearances, narrative references and actual page state have distinct scopes, and missing fields mean unavailable information. The supervisor uses a separate configuration snapshot without the model's creative global prompt; its configurable task prompt still applies. Writer and other generation calls retain global prompts.

Production and trials use the same per-rule protocol: `pass` means sufficient evidence satisfies the rule, `blocked` means a clear violation, and `uncertain` means necessary information is missing or ambiguous. A block needs a JSON Pointer, an exact source quote and a minimal revision. The backend validates enabled rule coverage and evidence before deriving page results. Only blocks trigger Writer revisions. Uncertainty is displayed explicitly; the compatible `passed=true` flag means no clear violation was found. Jev's automatic pass threshold remains unchanged.

Read-only trials select an existing project, task and page, using the unsaved rule form and saved model configuration. Trials do not save rules, rewrite pages, invoke Writer or change review status. Enabled Jev screens pages and routes uncertain results to the LLM; otherwise trials use the LLM. Expand each rule for context selections, status, actual probabilities, model, usage, queue/call timing and fallback reasons. Page usage is summed, while duration is wall time. The LLM provides decisions, explanations and verifiable source evidence; skipped stages provide no probabilities.

Run `python -m backend.tests.run_jev_context_comparison --report .codex-artifacts/jev-context-comparison.json --split development` for 40 fixed Chinese development cases, then `--split all` using the same report path for 40 held-out acceptance cases and option-order probes. This explicit command uses the saved SQLite key and makes real calls without modifying settings. The frozen baseline reproduces the former request. Reports include per-rule errors, invalid pages automatically passed, fallback ratio, tokens, calls and average/P50/P95 duration; LLM fallback measures routing only.

Run `python -m backend.tests.run_script_supervision_optimization --variant optimized --output .codex-artifacts/supervision-optimization.json` for the original 80 cases plus 40 fresh cases with predefined expectations and evidence. Each case measures the complete LLM-only and hybrid paths; `--boundaries` repeats nine boundaries three times (eight legal and one violation). Baseline and global-isolation comparisons must run from a source snapshot taken before the change, as described in the E2E README. Reports stay in `.codex-artifacts/` and do not change rules or thresholds.
