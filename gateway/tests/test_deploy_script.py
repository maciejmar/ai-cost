from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SCRIPT = ROOT / "deploy" / "deploy.sh"


def test_deploy_script_uses_existing_ai_cost_compose_project(tmp_path):
    app_dir = tmp_path / "app"
    deploy_dir = app_dir / "deploy"
    bin_dir = tmp_path / "bin"
    deploy_dir.mkdir(parents=True)
    bin_dir.mkdir()
    shutil.copy2(DEPLOY_SCRIPT, deploy_dir / "deploy.sh")
    (app_dir / ".env.agents").write_text(
        "GATEWAY_HOST_PORT=8190\nGATEWAY_UI_HOST_PORT=3190\n",
        encoding="utf-8",
    )

    docker_stub = bin_dir / "docker"
    docker_stub.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$DOCKER_CALLS\"\n",
        encoding="utf-8",
    )
    docker_stub.chmod(0o755)

    curl_stub = bin_dir / "curl"
    curl_stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    curl_stub.chmod(0o755)

    calls_file = tmp_path / "docker-calls.log"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
            "DOCKER_CALLS": str(calls_file),
            "DEPLOY_SKIP_PULL": "1",
        }
    )
    subprocess.run(
        ["bash", str(deploy_dir / "deploy.sh"), "test-tag"],
        cwd=app_dir,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    compose_calls = [
        call for call in calls_file.read_text(encoding="utf-8").splitlines()
        if call.startswith("compose ")
    ]
    assert compose_calls
    assert all("--project-name ai-cost" in call for call in compose_calls)
