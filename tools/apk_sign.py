"""Align, sign and verify an APK with the host's own key (tools/.keys/).

Shared by every APK builder. Uses java -jar apksigner.jar rather than the
apksigner.bat wrapper, which breaks on Windows paths with spaces or when Java
is not on PATH.
"""
import os
import secrets
import subprocess
from pathlib import Path

from deps import apk_tools

HERE = Path(__file__).resolve().parent
KEY_DIR = HERE / ".keys"
DEFAULT_KEYSTORE = KEY_DIR / "yeeps-buddy.keystore"


def ensure_keystore(keystore: Path, keytool: str) -> Path:
    """Create the signing key once. Returns its password file."""
    keystore = Path(keystore)
    password_file = Path(str(keystore) + ".pass")
    if keystore.exists() and not password_file.exists():
        raise ValueError(f"Your signing key needs its password file: {password_file}")
    if not keystore.exists():
        keystore.parent.mkdir(parents=True, exist_ok=True)
        password = secrets.token_urlsafe(24)
        subprocess.run([keytool, "-genkeypair", "-keystore", str(keystore), "-alias", "yeeps",
                        "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                        "-storepass", password, "-keypass", password,
                        "-dname", "CN=TrassEngine self-host"], check=True)
        password_file.write_text(password, encoding="utf-8")
        try:
            password_file.chmod(0o600)
        except OSError:
            pass
        print(f"Created your signing key: {keystore} (back it up with its .pass file)")
    return password_file


def align_sign_verify(raw: Path, output: Path, keystore: Path = DEFAULT_KEYSTORE,
                      page16: bool = True, ask=None) -> None:
    """raw (unsigned zip) -> output (aligned, signed, verified). output is only
    replaced after every check passes."""
    tools = apk_tools(ask)
    password_file = ensure_keystore(Path(keystore), tools["keytool"])
    work = Path(raw).parent
    aligned, signed = work / "aligned.apk", work / "signed.apk"
    page = ["-P", "16"] if page16 else ["-p"]
    env = dict(os.environ, JAVA_HOME=str(Path(tools["java"]).parent.parent))
    subprocess.run([tools["zipalign"], *page, "-f", "4", str(raw), str(aligned)], check=True)
    signer = [tools["java"], "-jar", tools["apksigner_jar"]]
    subprocess.run([*signer, "sign", "--ks", str(keystore), "--ks-pass", f"file:{password_file}",
                    "--out", str(signed), str(aligned)], check=True, env=env)
    subprocess.run([*signer, "verify", str(signed)], check=True, env=env)
    subprocess.run([tools["zipalign"], "-c", *(["-P", "16"] if page16 else []), "4", str(signed)], check=True)
    aligned.unlink(missing_ok=True)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    os.replace(signed, output)
