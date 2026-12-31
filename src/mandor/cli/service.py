import os
import shutil
import sys
from pathlib import Path

import typer

from mandor.cli.context import container_of
from mandor.sdk.errors import ErrorCode, MandorError

service_app = typer.Typer(help="Install Mandor as a user service.", no_args_is_help=True)


@service_app.command()
def install(ctx: typer.Context) -> None:
    """Install and enable a user-level systemd service."""
    if os.geteuid() == 0:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, "run `mandor service install` as your user, not root"
        )
    if shutil.which("systemctl") is None:
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            "systemd is not available; run `mandor up` under another process supervisor",
        )
    config = container_of(ctx).config_path.absolute()
    folder = Path.home() / ".config" / "systemd" / "user"
    path = folder / "mandor.service"
    command = shutil.which("mandor") or f"{sys.executable} -m mandor.cli.main"
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Unit]\nDescription=mandor\nAfter=network-online.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={config.parent}\nExecStart={command} --config {config} up\n"
        "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n",
        encoding="utf-8",
    )
    typer.echo(f"installed {path}")
    typer.echo(
        "enable it with `systemctl --user daemon-reload && systemctl --user enable --now mandor`"
    )
    typer.echo("if it should survive logout, run `loginctl enable-linger $USER`")


@service_app.command()
def uninstall() -> None:
    """Remove the user-level systemd service file."""
    path = Path.home() / ".config" / "systemd" / "user" / "mandor.service"
    try:
        path.unlink()
    except FileNotFoundError:
        typer.echo("no mandor service installed")
    else:
        typer.echo(f"removed {path}")
