#!/bin/bash
# От root на сервере. CRM не трогает: отдельный пользователь, папка и служба. Службу не запускает, это делает setup.py.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
[ -e /opt/dab-talent ] && { echo "СТОП: /opt/dab-talent уже есть, ничего не менял"; exit 1; }
id dabtalent >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/dab-talent --shell /usr/sbin/nologin dabtalent
install -d -m 755 /opt/dab-talent
install -m 644 "$SRC"/server.py "$SRC"/workflow.py "$SRC"/crm_tasks.py "$SRC"/deploy/setup.py /opt/dab-talent/
install -d -m 750 -o root -g dabtalent /etc/dab-talent
install -d -m 700 -o dabtalent -g dabtalent /var/lib/dab-talent
install -m 644 "$SRC"/deploy/dab-talent.service /etc/systemd/system/
systemctl daemon-reload
echo "ГОТОВО: файлы на месте, служба не запущена"
