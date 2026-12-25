import os
import sys
import subprocess
from time import sleep
from pathlib import Path

from rich.prompt import Confirm

from core import HackingTool, HackingToolsCollection, console
from constants import APP_INSTALL_DIR, APP_BIN_PATH, USER_CONFIG_DIR, REPO_URL
from audit import log_action


class UpdateTool(HackingTool):
    TITLE = "Update Tool or System"
    DESCRIPTION = "Update system packages or pull the latest hackingtool code"

    def __init__(self):
        super().__init__([
            ("Update System", self.update_sys),
            ("Update Hackingtool", self.update_ht),
        ], installable=False, runnable=False)

    def update_sys(self):
        from os_detect import CURRENT_OS, PACKAGE_UPDATE_CMDS
        mgr = CURRENT_OS.pkg_manager
        cmd = PACKAGE_UPDATE_CMDS.get(mgr)
        if cmd:
            is_root = hasattr(os, "geteuid") and os.geteuid() == 0
            priv = "" if (CURRENT_OS.system in ("macos", "windows") or is_root) else "sudo "
            # shell=True needed — cmd contains && chains; strings are hardcoded, not user input
            subprocess.run(f"{priv}{cmd}", shell=True, check=False)
        else:
            console.print("[warning]Unknown package manager — update manually.[/warning]")

    def update_ht(self):
        log_action("update", "Hackingtool")
        candidates = [APP_INSTALL_DIR, Path.cwd()]
        repo_dir = next(
            (path for path in candidates if (path / ".git").exists()),
            None,
        )
        if repo_dir is None:
            log_action("update", "Hackingtool", "failed", "Git checkout not found")
            console.print("[error]Hackingtool Git checkout not found.[/error]")
            console.print("[dim]Run from a cloned OSMXiter/hackingtool repository.[/dim]")
            return
        console.print(f"[bold cyan]Pulling latest OSMXiter/hackingtool code from {REPO_URL}...[/bold cyan]")
        result = subprocess.run(
            ["git", "pull", "--rebase"],
            cwd=str(repo_dir),
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            log_action("update", "Hackingtool", "failed", result.stderr.strip())
            console.print(f"[error]git pull failed:\n{result.stderr}[/error]")
            return
        pip = repo_dir / "venv" / "bin" / "pip"
        if pip.exists():
            subprocess.run([str(pip), "install", "-q", "-r",
                            str(repo_dir / "requirements.txt")])
        log_action("update", "Hackingtool", "completed")
        console.print("[success]✔ Hackingtool updated by OSMXiter source.[/success]")


class UninstallTool(HackingTool):
    TITLE = "Uninstall HackingTool"
    DESCRIPTION = "Remove hackingtool from system"

    def __init__(self):
        super().__init__([
            ("Uninstall", self.uninstall),
        ], installable=False, runnable=False)

    def uninstall(self):
        import shutil
        log_action("uninstall", "Hackingtool")
        console.print("[warning]This will remove hackingtool from your system.[/warning]")
        if not Confirm.ask("Continue?", default=False):
            log_action("uninstall", "Hackingtool", "cancelled")
            return

        if APP_INSTALL_DIR.exists():
            shutil.rmtree(str(APP_INSTALL_DIR))
            log_action("remove", "Hackingtool", "completed", str(APP_INSTALL_DIR))
            console.print(f"[success]✔ Removed {APP_INSTALL_DIR}[/success]")
        else:
            console.print(f"[dim]{APP_INSTALL_DIR} not found — already removed?[/dim]")

        if APP_BIN_PATH.exists():
            APP_BIN_PATH.unlink()
            console.print(f"[success]✔ Removed launcher {APP_BIN_PATH}[/success]")

        if Confirm.ask(f"Also remove user data at {USER_CONFIG_DIR}?", default=False):
            shutil.rmtree(str(USER_CONFIG_DIR), ignore_errors=True)
            console.print(f"[success]✔ Removed {USER_CONFIG_DIR}[/success]")

        console.print("[bold green]Hackingtool uninstalled. Goodbye.[/bold green]")
        sleep(1)
        sys.exit(0)


class ToolManager(HackingToolsCollection):
    TITLE = "Update or Uninstall | Hackingtool"
    TOOLS = [
        UpdateTool(),
        UninstallTool(),
    ]


if __name__ == "__main__":
    manager = ToolManager()
    manager.show_options()
