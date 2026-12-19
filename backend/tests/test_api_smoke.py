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
assert '/api/outline/projects/{project_id}/versions' in paths
assert '/api/outline/versions/{version_id}/confirm' in paths
assert '/api/outline/projects/{project_id}/characters' in paths
assert '/api/outline/characters/{character_id}/usage' in paths
assert '/api/outline/projects/{project_id}/characters/extract' in paths
assert '/api/outline/projects/{project_id}/character-extractions/pending' in paths
assert '/api/outline/character-extractions/{proposal_id}/apply' in paths
assert '/api/outline/character-extractions/{proposal_id}/discard' in paths
assert '/api/projects/{project_id}/scripts' in paths
assert '/api/scripts/{script_id}/plan/generate' in paths
assert '/api/scripts/{script_id}/plan' in paths
assert '/api/scripts/{script_id}/plan/preview-impact' in paths
assert '/api/scripts/{script_id}/plan/confirm' in paths
assert '/api/scripts/{script_id}/plan/unlock' in paths
assert '/api/scripts/{script_id}/write' in paths
assert '/api/scripts/{script_id}/review' in paths
assert '/api/scripts/{script_id}/sections' in paths
assert '/api/scripts/{script_id}/pages' in paths
assert '/api/scripts/pages/{page_id}' in paths
assert '/api/scripts/pages/{page_id}/script' in paths
assert '/api/scripts/pages/{page_id}/approve-manual' in paths
assert '/api/image-specs/pages/{page_id}' in paths
assert '/api/image-specs/scripts/{script_id}/compile' in paths
assert '/api/image-specs/script-tasks/{task_id}/compile' not in paths
assert '/api/image-specs/compilations/{compilation_id}' in paths
assert '/api/image-specs/presets' in paths
assert '/api/visual-settings/projects/{project_id}/assets/upload' in paths
assert '/api/visual-settings/projects/{project_id}/scenes' in paths
assert '/api/visual-settings/scenes/{scene_id}/usage' in paths
assert '/api/visual-settings/projects/{project_id}/props' in paths
assert '/api/visual-settings/props/{prop_id}/usage' in paths
assert '/api/visual-settings/projects/{project_id}/outfits' in paths
assert '/api/visual-settings/assets/{asset_id}/status' in paths
assert '/api/visual-settings/characters/{character_id}/visual-type' in paths
assert '/api/visual-settings/outline-characters/{character_id}/visual-type' not in paths
assert '/api/image-generation/runs/{run_id}' in paths
assert '/api/image-generation/scripts/{script_id}/batches' in paths
assert '/api/image-generation/batches/{batch_task_id}' in paths
assert '/api/image-generation/scripts/{script_id}/generate' in paths
assert '/api/image-generation/scripts/{script_id}/continue' not in paths
assert '/api/scripts/{script_id}/drawing-versions' in paths
assert '/api/image-generation/batches/{batch_task_id}/continue' in paths
assert '/api/image-generation/pages/{page_id}/generate' in paths
assert '/api/image-generation/script-tasks/{task_id}/generate' not in paths
assert '/api/image-generation/tasks/{task_id}/suspend' not in paths
assert '/api/consistency-evaluations/batches/{batch_task_id}/readiness' in paths
assert '/api/consistency-evaluations/batches/{batch_task_id}' in paths
assert '/api/consistency-evaluations/tracks/{track_id}/adopt' in paths
assert '/api/consistency-evaluations/tasks/{task_id}/events' not in paths
assert '/api/image-generation/workflows' not in paths
assert '/api/visual-settings/projects/{project_id}/styles' not in paths
assert '/api/settings/consistency-evaluation' in paths
assert '/api/references/projects/{project_id}/prompt-preview' in paths
assert '/api/references/projects/{project_id}/prompt-preview/batch' in paths
assert '/api/references/outline-versions/{outline_version_id}/characters' not in paths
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
        table_names = set(inspector.get_table_names())
        assert {
            'stored_object',
            'background_job',
            'job_event',
            'project_character',
            'character_extraction_proposal',
            'project_scene',
            'project_prop',
            'comic_script',
            'script_section',
            'script_section_scene',
            'script_section_character',
            'comic_page_character',
        } <= table_names
        assert {
            'outline_character',
            'script_generation_task',
            'script_scene',
            'scene_visual_version',
            'script_character',
            'reference_subject',
            'model_profile',
            'style_profile',
            'continuity_compilation',
            'continuity_event',
            'visual_state_snapshot',
        }.isdisjoint(table_names)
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
        assert {'batch_task_id', 'script_id', 'source_hash', 'thresholds', 'metric_version'} <= evaluation_columns
        assert 'heartbeat_at' not in evaluation_columns
        reference_task_columns = {
            item['name'] for item in inspector.get_columns('reference_generation_task')
        }
        assert {
            'entity_type',
            'character_id',
            'scene_id',
            'prop_id',
            'tool_preset_id',
            'candidate_count',
            'prompt_snapshot',
            'progress',
            'approved_candidate_index',
        } <= reference_task_columns
        assert 'outline_character_id' not in reference_task_columns
        assert 'heartbeat_at' not in reference_task_columns
        assert 'style_profile_id' not in reference_task_columns
        generation_task_columns = {
            item['name'] for item in inspector.get_columns('generation_task')
        }
        assert 'script_id' in generation_task_columns
        assert 'heartbeat_at' not in generation_task_columns
        assert 'error_code' in generation_task_columns
        comic_script_columns = {
            item['name'] for item in inspector.get_columns('comic_script')
        }
        assert {'project_id', 'outline_version_id', 'total_pages', 'plan_status', 'plan_confirmed_at'} <= comic_script_columns
        comic_page_columns = {
            item['name'] for item in inspector.get_columns('comic_page')
        }
        assert {
            'script_id',
            'planned_scene_id',
            'plan_beat',
            'plan_version',
            'script_plan_version',
            'scene_id',
            'script_source',
        } <= comic_page_columns
        visual_asset_columns = {
            item['name'] for item in inspector.get_columns('visual_asset')
        }
        assert {'entity_type', 'character_id', 'scene_id', 'prop_id', 'object_id'} <= visual_asset_columns
        assert 'storage_kind' not in visual_asset_columns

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
