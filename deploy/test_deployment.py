"""在临时目录/替身工具中验证部署生命周期；绝不管理宿主服务。"""

import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="newslens-deploy-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "project with spaces"
        self.root.mkdir()
        self.units = self.root / "units"
        self.units.mkdir()
        for name in ("start.sh", "stop.sh", "status.sh"):
            content = (ROOT / name).read_text().replace("/etc/systemd/system", "${MOCK_UNITS}")
            (self.root / name).write_text(content)
        for name in ("backend/app", "backend/skills", "backend/alembic", "web/dist", "deploy"):
            (self.root / name).mkdir(parents=True)
        for name in ("alembic.ini", "pyproject.toml", "uv.lock", ".env"):
            (self.root / "backend" / name).write_text("test")
        (self.root / "web/dist/index.html").write_text("test artifact")
        shutil.copy(ROOT / "deploy/render-unit.py", self.root / "deploy/render-unit.py")
        (self.root / "deploy/preflight.py").write_text("print('mock preflight')\n")
        (self.root / "deploy/check-running.py").write_text(
            "import os,sys\nfrom pathlib import Path\n"
            "fail = os.getenv('FAIL_HEALTH') and Path(sys.argv[1]).name!='previous'\n"
            "sys.exit(1 if fail else 0)\n"
        )
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = os.environ | {
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "MOCK_UNITS": str(self.units),
            "MOCK_LOG": str(self.root / "commands.log"),
            "MOCK_STATE": str(self.root / "state.json"),
        }
        self.executable("pnpm", '#!/bin/sh\n[ -z "$FAIL_BUILD" ] || exit 9\n')
        self.executable(
            "uv",
            """#!/usr/bin/env python3
import os,pathlib,sys
if sys.argv[1:]==['sync','--locked','--no-dev']:
    target=pathlib.Path('.venv/bin/python'); target.parent.mkdir(parents=True)
    code='#!/bin/sh\\nif [ "$1" = -m ]; then\\n'
    code+='echo "$@" > "$MOCK_LOG.foreground"; exit 0; fi\\n'
    target.write_text(code+'exec /usr/bin/python3 "$@"\\n')
    target.chmod(0o755)
""",
        )
        self.executable(
            "systemctl",
            """#!/usr/bin/env python3
import json,os,pathlib,signal,sys
args=sys.argv[1:]; command=args[0]
with open(os.environ['MOCK_LOG'],'a') as f: f.write(' '.join(args)+'\\n')
p=pathlib.Path(os.environ['MOCK_STATE']); state=json.loads(p.read_text()) if p.exists() else {}
units=[a for a in args if a.endswith('.service')]
if command in ('is-active','is-enabled'):
    raise SystemExit(0 if state.get(units[0],{}).get(command,False) else 3)
for unit in units:
    s=state.setdefault(unit,{})
    if command in ('start','stop'): s['is-active']=command=='start'
    if command in ('enable','disable'): s['is-enabled']=command=='enable'
p.write_text(json.dumps(state))
marker=pathlib.Path(os.environ['MOCK_LOG']+'.interrupted')
if command=='start' and os.getenv('INTERRUPT') and not marker.exists():
    marker.touch()
    os.kill(os.getppid(),signal.SIGTERM)
""",
        )

    def executable(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o755)

    def run_script(self, name="start.sh", *args, **env):
        return subprocess.run(
            ["bash", str(self.root / name), *args],
            cwd="/tmp",
            env=self.env | env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def seed_previous(self):
        previous = self.root / "runtime/builds/previous"
        previous.mkdir(parents=True)
        (previous / "build.json").write_text('{"build_id":"previous"}')
        (self.root / "runtime/current").symlink_to(previous)
        for role in ("api", "worker"):
            (self.units / f"newslens-{role}.service").write_text("previous unit")
        state = {
            f"newslens-{role}.service": {"is-active": True, "is-enabled": True}
            for role in ("api", "worker")
        }
        Path(self.env["MOCK_STATE"]).write_text(json.dumps(state))
        return previous

    def test_status_is_readonly_and_returns_failure(self):
        result = self.run_script("status.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "runtime").exists())

    def test_success_stop_preserves_artifact_and_foreground_avoids_lock(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        artifact = (self.root / "runtime/current").resolve()
        self.assertTrue((artifact / "build.json").exists())
        with (self.root / "runtime/.deploy.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            foreground = self.run_script("start.sh", "--systemd", "api")
            self.assertEqual(foreground.returncode, 0, foreground.stderr)
            self.assertIn(
                "--no-proxy-headers", Path(self.env["MOCK_LOG"] + ".foreground").read_text()
            )
            self.assertNotEqual(self.run_script().returncode, 0)
            self.assertEqual(self.run_script("stop.sh", "--systemd", "worker").returncode, 0)
        self.assertEqual(self.run_script("stop.sh").returncode, 0)
        self.assertEqual((self.root / "runtime/current").resolve(), artifact)
        self.assertTrue((self.root / "backend/.env").exists())
        self.assertNotEqual(self.run_script("status.sh").returncode, 0)

    def test_build_failure_does_not_touch_previous(self):
        previous = self.seed_previous()
        result = self.run_script(FAIL_BUILD="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "runtime/current").resolve(), previous)
        self.assertFalse(Path(self.env["MOCK_LOG"]).exists())

    def test_health_failure_and_interrupt_restore_previous(self):
        previous = self.seed_previous()
        for env in ({"FAIL_HEALTH": "1"}, {"INTERRUPT": "1"}):
            result = self.run_script(**env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((self.root / "runtime/current").resolve(), previous)
            for role in ("api", "worker"):
                unit = f"newslens-{role}.service"
                self.assertEqual((self.units / unit).read_text(), "previous unit")
                self.assertTrue(
                    json.loads(Path(self.env["MOCK_STATE"]).read_text())[unit]["is-active"]
                )

    def test_first_install_failure_removes_new_units(self):
        result = self.run_script(FAIL_HEALTH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "runtime/current").exists())
        self.assertFalse(list(self.units.iterdir()))


if __name__ == "__main__":
    unittest.main()
