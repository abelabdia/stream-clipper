"""Stream Clipper: opens the app window. Run with:  .venv\\Scripts\\pythonw.exe -m app.main"""
import ctypes
import sys
import threading
from pathlib import Path

import webview

from app import core
from app.server import serve

APP_ID = "StreamClipper.App"
ICON = Path(__file__).resolve().parent / "icon.ico"


def _own_taskbar_identity():
    """Without this, Windows groups the window under python.exe and shows Python's icon."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


def _set_window_icon(window):
    """Put our icon on the window itself (title bar, taskbar, Alt+Tab)."""
    try:
        hwnd = window.native.Handle.ToInt64()
        u = ctypes.windll.user32
        u.LoadImageW.restype = ctypes.c_void_p
        u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        for which, metric in ((1, 11), (0, 49)):   # ICON_BIG / SM_CXICON, ICON_SMALL / SM_CXSMICON
            size = u.GetSystemMetrics(metric)
            hicon = u.LoadImageW(None, str(ICON), 1, size, size, 0x10)   # IMAGE_ICON, LR_LOADFROMFILE
            if hicon:
                u.SendMessageW(hwnd, 0x80, which, hicon)                 # WM_SETICON
    except Exception:
        pass


def main():
    _own_taskbar_identity()
    core._clean_old_recordings()
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 0
    httpd = serve(port)
    port = httpd.server_address[1]
    # "localhost" (not 127.0.0.1) so the Twitch player accepts parent=localhost.
    url = f"http://localhost:{port}/"
    if "--server-only" in sys.argv:  # debug: serve without opening the window
        print(url, flush=True)
        httpd.serve_forever()
        return
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    window = webview.create_window(f"Stream Clipper {core.APP_VERSION}", url, width=1440, height=920,
                                   min_size=(1100, 720), background_color="#0f1115")
    window.events.shown += lambda: _set_window_icon(window)
    webview.start(private_mode=False, icon=str(ICON))
    core.live_stop()


if __name__ == "__main__":
    main()
