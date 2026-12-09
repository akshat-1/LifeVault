"""Optional local desktop notifications (off by default), one per item per day."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys

log = logging.getLogger(__name__)


def notify(title: str, body: str) -> bool:
    """Best effort, cross-platform. Never raises. Arguments are passed without a shell."""
    try:
        if sys.platform.startswith("linux") and shutil.which("notify-send"):
            subprocess.run(
                ["notify-send", "--app-name=LifeVault", title, body], timeout=5, check=False
            )
            return True
        if sys.platform == "darwin":
            script = (
                "on run argv\n"
                "display notification (item 2 of argv) with title (item 1 of argv)\n"
                "end run"
            )
            subprocess.run(["osascript", "-e", script, title, body], timeout=5, check=False)
            return True
        if sys.platform == "win32":
            ps = (
                "param($t,$b);[void][Windows.UI.Notifications.ToastNotificationManager,"
                "Windows.UI.Notifications,ContentType=WindowsRuntime];"
                "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(1);"
                "$n=$x.GetElementsByTagName('text');$n.Item(0).AppendChild($x.CreateTextNode($t))|Out-Null;"
                "$n.Item(1).AppendChild($x.CreateTextNode($b))|Out-Null;"
                "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('LifeVault')"
                ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"& {{{ps}}}", title, body],
                timeout=10, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )  # fmt: skip
            return True
    except (OSError, subprocess.SubprocessError):
        log.debug("desktop notification failed", exc_info=True)
    return False
