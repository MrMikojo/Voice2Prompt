"""Create Voice2Prompt shortcuts on the Desktop and in the Start menu.

    python make_shortcut.py

The shortcut runs app.py with pythonw, so no console window opens. Output that
would have gone to the console is written to app.log instead.
"""
import os
import subprocess
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ICON = os.path.join(APP_DIR, "icon.ico")


def make_icon(path=ICON):
    """Draw the app's orb (accent circle, cream core) as a multi-size .ico."""
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((8, 8, size - 8, size - 8), fill="#1f1e1d")
    d.ellipse((34, 34, size - 34, size - 34), fill="#d97757")
    d.ellipse((84, 84, size - 84, size - 84), fill="#e8e1d4")
    img.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path


def pythonw():
    exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return exe if os.path.exists(exe) else sys.executable


def create_shortcut(lnk_path, icon):
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:V2P_LNK);"
        "$s.TargetPath = $env:V2P_EXE;"
        "$s.Arguments = '\"' + $env:V2P_APP + '\"';"
        "$s.WorkingDirectory = $env:V2P_DIR;"
        "$s.IconLocation = $env:V2P_ICON + ',0';"
        "$s.Description = 'Voice2Prompt: talk to a local Ollama model';"
        "$s.Save()"
    )
    env = dict(os.environ, V2P_LNK=lnk_path, V2P_EXE=pythonw(),
               V2P_APP=os.path.join(APP_DIR, "app.py"), V2P_DIR=APP_DIR, V2P_ICON=icon)
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, check=True)


def shell_folder(name):
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"[Environment]::GetFolderPath('{name}')"],
        capture_output=True, text=True, check=True)
    return out.stdout.strip()


def main():
    icon = ICON if os.path.exists(ICON) else make_icon()  # icon.ico ships in the repo
    targets = [
        os.path.join(shell_folder("Desktop"), "Voice2Prompt.lnk"),
        os.path.join(shell_folder("Programs"), "Voice2Prompt.lnk"),
        os.path.join(APP_DIR, "Voice2Prompt.lnk"),
    ]
    for lnk in targets:
        create_shortcut(lnk, icon)
        print("Created", lnk)


if __name__ == "__main__":
    main()
