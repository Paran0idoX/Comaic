import pytest

from backend.i18n.errors import AppError
from backend.models.comic import ImageGenerationToolPreset
from backend.services.renderer_backends import ComfyUIBackend, RendererSubmission


class FakeComfyClient:
    def __init__(self, history):
        self.history = history

    def get_history(self, _prompt_id):
        return self.history

    @staticmethod
    def extract_output_images(history, prompt_id):
        from backend.tools.comfyui_client import ComfyUIClient

        return ComfyUIClient.extract_output_images(history, prompt_id)

    @staticmethod
    def extract_execution_error(history, prompt_id):
        from backend.tools.comfyui_client import ComfyUIClient

        return ComfyUIClient.extract_execution_error(history, prompt_id)


def _submission() -> RendererSubmission:
    return RendererSubmission(
        external_id="prompt-1",
        applied_spec={},
        workflow={},
        workflow_hash="hash",
        degradations=[],
        seed_applied=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("partial_output", [False, True])
async def test_comfy_wait_raises_immediately_for_execution_error(partial_output) -> None:
    client = FakeComfyClient(
        {
            "prompt-1": {
                "outputs": ({"preview": {"images": [{"filename": "reference-preview.png", "type": "temp"}]}}
                            if partial_output else {}),
                "status": {
                    "status_str": "error",
                    "messages": [
                        [
                            "execution_error",
                            {
                                "node_id": "47",
                                "node_type": "KSampler",
                                "exception_type": "RuntimeError",
                                "exception_message": "out of memory",
                            },
                        ]
                    ],
                },
            }
        }
    )
    backend = ComfyUIBackend(ImageGenerationToolPreset(), client)

    with pytest.raises(AppError) as captured:
        await backend.wait(
            _submission(),
            poll_interval_seconds=0.001,
            timeout_seconds=1,
        )

    assert captured.value.code == "image_generation.comfyui_execution_failed"
    assert "node 47" in str(captured.value)


@pytest.mark.asyncio
async def test_comfy_wait_has_external_timeout() -> None:
    backend = ComfyUIBackend(ImageGenerationToolPreset(), FakeComfyClient({}))

    with pytest.raises(AppError) as captured:
        await backend.wait(
            _submission(),
            poll_interval_seconds=0.001,
            timeout_seconds=0.01,
        )

    assert captured.value.code == "image_generation.comfyui_timeout"


def test_comfyui_client_bypasses_env_proxy_for_loopback_only() -> None:
    """本机回环地址的 ComfyUIClient 自动绕过环境代理，远端地址保持代理继承。"""
    from backend.tools.comfyui_client import ComfyUIClient

    assert ComfyUIClient("http://127.0.0.1:8188")._session.trust_env is False
    assert ComfyUIClient("http://localhost:8188")._session.trust_env is False
    assert ComfyUIClient("http://192.168.1.50:8188")._session.trust_env is True


def test_comfyui_client_check_workflow_nodes_reports_missing_and_ok(monkeypatch) -> None:
    """check_workflow_nodes 逐项校验工作流节点是否存在于 ComfyUI /object_info。"""
    from backend.tools.comfyui_client import ComfyUIClient

    client = ComfyUIClient("http://127.0.0.1:8188")

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._payload

    def fake_get(url: str, timeout: float = 10.0):
        del timeout
        if url.endswith("/queue"):
            return FakeResp(200, {"queue_running": [], "queue_pending": []})
        if url.endswith("/object_info/KSampler"):
            return FakeResp(200, {"KSampler": {"input": {}}})
        if url.endswith("/object_info/MissingNode"):
            return FakeResp(200, {})
        return FakeResp(404, {})

    monkeypatch.setattr(client._session, "get", fake_get)
    workflow = {
        "1": {"class_type": "KSampler", "inputs": {}},
        "2": {"class_type": "MissingNode", "inputs": {}},
        "3": {"class_type": "KSampler", "inputs": {}},
    }
    report = client.check_workflow_nodes(workflow)
    assert report["reachable"] is True
    assert report["checked_node_types"] == 2
    assert report["missing_node_types"] == ["MissingNode"]
    assert report["error"] is None


def test_check_comfyui_tool_endpoint_validates_json_and_returns_report(monkeypatch) -> None:
    """POST /api/image-generation/tools/check-comfyui 返回节点校验报告并拒绝非法 JSON。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import backend.api.image_generation as api_module

    class StubClient:
        def __init__(self, base_url: str):
            self.base_url = base_url

        def check_workflow_nodes(self, workflow):
            return {
                "reachable": True,
                "base_url": self.base_url,
                "checked_node_types": len(workflow or {}),
                "missing_node_types": [],
                "error": None,
            }

    monkeypatch.setattr(api_module, "ComfyUIClient", StubClient)
    app = FastAPI()
    app.include_router(api_module.router)
    client = TestClient(app)

    ok_resp = client.post(
        "/api/image-generation/tools/check-comfyui",
        json={
            "comfy_base_url": "http://127.0.0.1:8188",
            "workflow_json": '{"1": {"class_type": "KSampler", "inputs": {}}}',
        },
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["reachable"] is True
    assert ok_resp.json()["checked_node_types"] == 1

    bad_resp = client.post(
        "/api/image-generation/tools/check-comfyui",
        json={"workflow_json": "{not json"},
    )
    assert bad_resp.status_code == 400
