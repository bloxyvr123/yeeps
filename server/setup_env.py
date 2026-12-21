"""Create server/.env from .env.example on first run, with a random headset-key
pepper and control-panel password. On later runs it only adds settings that
newer versions introduced (never changes existing values).
start.bat / start.sh run this; you can also run it by hand: python setup_env.py"""
import os
import secrets
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(HERE, ".env")
EXAMPLE = os.path.join(HERE, ".env.example")


def _keys(text: str) -> set:
    return {line.split("=", 1)[0].strip() for line in text.splitlines()
            if "=" in line and not line.lstrip().startswith("#")}


def set_value(name: str, value: str) -> None:
    """Set NAME=value in .env, replacing an existing line or appending one."""
    lines = open(ENV, encoding="utf-8").read().splitlines() if os.path.exists(ENV) else []
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == name and not line.lstrip().startswith("#"):
            lines[i] = f"{name}={value}"
            break
    else:
        lines.append(f"{name}={value}")
    with open(ENV, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def main() -> None:
    created = not os.path.exists(ENV)
    if created:
        shutil.copyfile(EXAMPLE, ENV)
        text = open(ENV, encoding="utf-8").read()
        text = text.replace("DEVICE_KEY_PEPPER=\n", f"DEVICE_KEY_PEPPER={secrets.token_hex(32)}\n", 1)
        with open(ENV, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    text = open(ENV, encoding="utf-8").read()
    if "ADMIN_PASSWORD" not in _keys(text) or "\nADMIN_PASSWORD=\n" in "\n" + text:
        set_value("ADMIN_PASSWORD", secrets.token_urlsafe(9))
    if created:
        print("=" * 64)
        print(" Created server/.env (your server settings).")
        print(" Using a database on this PC by default: edit MONGO_URI in .env for Atlas.")
        print("=" * 64)
        sys.stdout.flush()


if __name__ == "__main__":
    main()
