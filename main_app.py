"""iPhone Location Spoofer: where the app starts.

Handles two modes:
  --tunneld   : Run tunneld server (launched with admin rights by the app itself), until that app is gone
  (default)   : Launch the local server and a native window
"""

import sys
import threading
import time

if __name__ == "__main__" and "--tunneld" in sys.argv:
    from tunnel_service import belong_to, run_tunneld_directly
    belong_to(sys.argv[sys.argv.index("--tunneld") + 1:])
    run_tunneld_directly()
    sys.exit(0)

import app
import storage
from errors import StorageError


def run_window():
    """Private mode would wipe the saved settings at every start, also those of a copy that is already open."""
    import webview
    webview.start(private_mode=False, storage_path=storage.DATA_DIR)


def save_file(window, name, content):
    """Ask where to save. True only when the file was written."""
    import webview
    chosen = window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name)
    if not chosen:
        return False
    path = chosen if isinstance(chosen, str) else chosen[0]
    try:
        storage.replace_file(path, content, private=False)
    except OSError as e:
        raise StorageError("Could not save the file there. Pick another folder and try again.") from e
    return True


def paste():
    """What Cmd+V does. The page hears of it as if the keys were pressed."""
    import AppKit
    from PyObjCTools import AppHelper
    AppHelper.callAfter(AppKit.NSApp.sendAction_to_from_, "paste:", None, None)


def show_window():
    import webview
    window = webview.create_window(
        "iPhone Spoofer",
        f"http://127.0.0.1:{app.PORT}",
        width=1280,
        height=800,
        min_size=(900, 600),
        background_color="#0a0a0f",
        text_select=False,
    )
    # Quitting from the Mac menu ends the program without coming back here, so clean up as the window closes.
    window.events.closing += app.connection.close
    app.save_file = lambda name, content: save_file(window, name, content)
    app.paste = paste if sys.platform == "darwin" else None
    run_window()


def show_browser():
    import webbrowser
    print(f"[*] Opening http://127.0.0.1:{app.PORT}")
    webbrowser.open(f"http://127.0.0.1:{app.PORT}")
    while True:
        time.sleep(1)


def show_message(text):
    """An app without a terminal has only its window to speak through."""
    print(f"[!] {text}")
    try:
        import webview
        webview.create_window("iPhone Spoofer", html=(
            '<body style="font:15px system-ui;background:#0a0a0f;color:#e2e8f0;display:grid;place-items:center;'
            f'height:90vh;text-align:center;padding:0 24px">{text}</body>'), width=420, height=200)
        run_window()
    except Exception as e:
        print(f"[!] No window: {e!r}")


def main():
    server = app.open_server()
    if server is None:
        return show_message(app.port_taken_message())
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        app.start_background()
        try:
            show_window()
        except Exception as e:
            print(f"[!] No window: {e!r}")
            app.save_file = app.paste = None
            show_browser()
    except KeyboardInterrupt:
        pass
    finally:
        app.connection.close()


if __name__ == "__main__":
    main()
