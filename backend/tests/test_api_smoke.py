import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_application_starts_and_exposes_p0_routes(tmp_path: Path) -> None:
    database = tmp_path / "api.sqlite3"
    code = """
import asyncio
from sqlalchemy import inspect

from backend.main import app, health
from backend.db.engine import get_engine
from backend.jobs.runner import get_job_runtime
from backend.models.enums import JobKind

assert set(get_job_runtime().registry.handlers()) == set(JobKind)

paths = {route.path for route in app.routes}
assert '/api/image-specs/script-tasks/{task_id}/compile' in paths
assert '/api/image-specs/script-tasks/{task_id}/compile/stream' not in paths
assert '/api/image-specs/compilations/{compilation_id}' in paths
assert '/api/image-specs/presets' in paths
assert '/api/visual-settings/projects/{project_id}/assets/upload' in paths
assert '/api/visual-settings/configurations/{kind}/{item_id}/status' in paths
assert '/api/visual-settings/assets/{asset_id}/status' in paths
assert '/api/image-generation/runs/{run_id}' in paths
assert '/api/image-generation/script-tasks/{task_id}/batches' in paths
assert '/api/image-generation/batches/{batch_task_id}' in paths
assert '/api/image-generation/script-tasks/{task_id}/generate' in paths
assert '/api/image-generation/script-tasks/{task_id}/continue' in paths
assert '/api/image-generation/batches/{batch_task_id}/continue' in paths
assert '/api/image-generation/pages/{page_id}/generate' in paths
assert '/api/image-generation/script-tasks/{task_id}/generate/stream' not in paths
assert '/api/image-generation/script-tasks/{task_id}/continue/stream' not in paths
assert '/api/image-generation/batches/{batch_task_id}/continue/stream' not in paths
assert '/api/image-generation/pages/{page_id}/generate/stream' not in paths
assert '/api/image-generation/tasks/{task_id}/suspend' not in paths
assert '/api/consistency-evaluations/batches/{batch_task_id}/readiness' in paths
assert '/api/consistency-evaluations/batches/{batch_task_id}' in paths
assert '/api/consistency-evaluations/tracks/{track_id}/adopt' in paths
assert '/api/consistency-evaluations/tasks/{task_id}/events' not in paths
assert '/api/consistency-evaluations/script-tasks/{script_task_id}/gate' not in paths
assert '/api/image-generation/workflows' not in paths
assert '/api/visual-settings/projects/{project_id}/styles' not in paths
assert '/api/image-specs/script-tasks/{task_id}/continuity' not in paths
assert '/api/settings/consistency-evaluation' in paths
assert '/api/visual-settings/outline-characters/{character_id}/visual-type' in paths
assert '/api/references/projects/{project_id}/prompt-preview' in paths
assert '/api/references/projects/{project_id}/prompt-preview/batch' in paths
assert '/api/references/outline-versions/{outline_version_id}/characters' in paths
assert '/api/references/projects/{project_id}/characters' in paths
assert '/api/references/projects/{project_id}/generation-tasks' in paths
assert '/api/references/generation-tasks/{task_id}/events' not in paths
assert '/api/references/generation-tasks/{task_id}/suspend' not in paths
assert '/api/references/generation-tasks/{task_id}/continue' in paths
assert '/api/references/generation-tasks/{task_id}/candidate-sets/{candidate_index}/approve' in paths
assert '/api/jobs' in paths
assert '/api/jobs/{job_id}' in paths
assert '/api/jobs/{job_id}/events' in paths
assert '/api/jobs/{job_id}/suspend' in paths
assert '/api/objects/{object_id}/content' in paths
assert '/api/references/images/{image_id}/file' not in paths
assert '/api/visual-settings/assets/{asset_id}/file' not in paths
assert '/api/image-generation/images/{image_id}/file' not in paths
assert all(not path.startswith('/api/image-prompts') for path in paths)
assert all(not path.startswith('/api/visual-bible') for path in paths)
assert all(not path.startswith('/api/character-references') for path in paths)
assert all(not path.startswith('/api/reference-images') for path in paths)

async def smoke():
    async with app.router.lifespan_context(app):
        assert health() == {'status': 'ok'}
        inspector = inspect(get_engine())
        assert {'stored_object', 'background_job', 'job_event'} <= set(inspector.get_table_names())
        assert 'model_profile' not in inspector.get_table_names()
        assert {'style_profile', 'continuity_compilation', 'continuity_event', 'visual_state_snapshot'}.isdisjoint(inspector.get_table_names())
        spec_columns = {item['name'] for item in inspector.get_columns('image_spec')}
        assert 'prompt_type' in spec_columns
        assert 'context_hash' in spec_columns
        assert 'model_profile_id' not in spec_columns
        assert 'generation_mode' not in spec_columns
        assert 'style_profile_id' not in spec_columns
        assert 'snapshot_id' not in spec_columns
        evaluation_columns = {
            item['name'] for item in inspector.get_columns('consistency_evaluation_task')
        }
        assert {'batch_task_id', 'source_hash', 'thresholds', 'metric_version'} <= evaluation_columns
        assert 'heartbeat_at' not in evaluation_columns
        reference_task_columns = {
            item['name'] for item in inspector.get_columns('reference_generation_task')
        }
        assert {
            'outline_character_id',
            'tool_preset_id',
            'candidate_count',
            'prompt_snapshot',
            'progress',
            'approved_candidate_index',
        } <= reference_task_columns
        assert 'heartbeat_at' not in reference_task_columns
        assert 'style_profile_id' not in reference_task_columns
        generation_task_columns = {
            item['name'] for item in inspector.get_columns('generation_task')
        }
        assert 'heartbeat_at' not in generation_task_columns
        assert 'error_code' in generation_task_columns
        script_task_columns = {
            item['name'] for item in inspector.get_columns('script_generation_task')
        }
        assert 'heartbeat_at' not in script_task_columns
        assert 'error_code' in script_task_columns
        comic_page_columns = {
            item['name'] for item in inspector.get_columns('comic_page')
        }
        assert 'script_source' in comic_page_columns

asyncio.run(smoke())
"""
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite:///{database}"
    environment["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(ROOT), environment.get("PYTHONPATH")) if value
    )
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=environment,
        check=True,
        text=True,
        capture_output=True,
    )
