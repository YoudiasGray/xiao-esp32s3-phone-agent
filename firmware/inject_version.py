"""PlatformIO pre-script to inject FW_VERSION and BOARD_VARIANT macros."""

from pathlib import Path

Import("env")  # type: ignore[name-defined]

project_dir = Path(env["PROJECT_DIR"])
version_file = project_dir.parent / "VERSION"
fw_version = "0.0.0-dev"
if version_file.is_file():
    raw = version_file.read_text(encoding="utf-8").strip()
    if raw:
        fw_version = raw

board_variant = str(env["PIOENV"]).replace("_", "-")

env.Append(
    CPPDEFINES=[
        ("FW_VERSION", env.StringifyMacro(fw_version)),
        ("BOARD_VARIANT", env.StringifyMacro(board_variant)),
    ]
)
