"""渲染固定两个项目角色的 unit，不创建账号。"""

import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
role = sys.argv[2]
if role not in ("api", "worker"):
    raise SystemExit("未知角色")


# systemd 路径按一个参数引用，支持空格；% 和 shell 无关但会被 unit 展开。
def quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


print(f"""[Unit]
Description=NewsLens {role}
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=exec
User=root
WorkingDirectory={str(root).replace("%", "%%")}
ExecStart={quote(root / "start.sh")} --systemd {role}
ExecStop={quote(root / "stop.sh")} --systemd {role}
Restart=on-failure
RestartSec=5
TimeoutStopSec=60
KillMode=control-group
UMask=0077
Environment=PYTHONDONTWRITEBYTECODE=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths={quote(root / "var")}
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6

[Install]
WantedBy=multi-user.target
""")
