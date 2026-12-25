#!/usr/bin/env python3
"""Start a small game in Chromium with every Web template of a release.

A template that does not start the game stops the release.
Usage: check_web_templates.py <folder with the templates> <template.zip>...
Needs the Python package playwright and its Chromium.
"""
import functools
import http.server
from pathlib import Path
import sys
import tempfile
import threading
import time
import zipfile

PROOF = "The Web template started the game"
SECONDS = 90
GAME = {
    "project.godot": 'config_version=5\n\n[application]\nconfig/name="Web template check"\nrun/main_scene="res://main.tscn"\n\n'
    '[rendering]\nrenderer/rendering_method="gl_compatibility"\n',
    "main.tscn": '[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
    '[node name="Main" type="Node"]\nscript = ExtResource("1")\n',
    # The message comes after a frame, so the main loop runs too.
    "main.gd": f'''extends Node

func _ready() -> void:
	await get_tree().process_frame
	if luau_works():
		print("{PROOF}")
	else:
		print("START FAILED: a compiled Luau script does not load")

# An export leaves a compiled file and a redirect in place of a Luau script. Versions before 4.8 cannot load them.
func luau_works() -> bool:
	if Engine.get_version_info().hex < 0x040800 or not ClassDB.class_exists("LuauScript"):
		return true
	var classes: Object = ClassDB
	var code: PackedByteArray = classes.call("class_call_static", "Luau", "compile", "return gdclass({{ extends = 'Node', answer = function(self) return 42 end }})", null)
	var file := FileAccess.open("user://check.luauc", FileAccess.WRITE)
	file.store_buffer(code)
	file.close()
	file = FileAccess.open("user://check.luau.remap", FileAccess.WRITE)
	file.store_string('[remap]\\n\\npath="user://check.luauc"\\n')
	file.close()
	var script: Script = load("user://check.luau")
	if script == null:
		return false
	var node := Node.new()
	node.set_script(script)
	var answer: Variant = node.call("answer") if node.has_method("answer") else null
	node.free()
	return answer == 42
''',
}
PAGE = """<!DOCTYPE html><html><body><canvas id="canvas"></canvas><script src="blazium.js"></script><script>
new Engine({canvas: document.getElementById("canvas"), executable: "blazium", mainPack: "game.zip", gdextensionLibs: [],
args: [], fileSizes: {}, focusCanvas: false, canvasResizePolicy: 0}).startGame().catch((e) => console.error("START FAILED " + e));
</script></body></html>"""


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".wasm": "application/wasm"}

    def end_headers(self):
        # Templates with threads only work on an isolated page.
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        super().end_headers()

    def log_message(self, *_args):
        pass


def start(browser, template):
    """Return None when the game started, else what the browser said."""
    said = []
    failed = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        with zipfile.ZipFile(template) as archive:
            archive.extractall(directory)
        with zipfile.ZipFile(Path(directory, "game.zip"), "w") as game:
            for name, text in GAME.items():
                game.writestr(name, text)
        Path(directory, "check.html").write_text(PAGE, encoding="utf-8")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=directory))
        server.handle_error = lambda *_args: None  # The page closes while a file is still loading.
        threading.Thread(target=server.serve_forever, daemon=True).start()
        page = browser.new_page()
        page.on("console", lambda message: said.append(message.text))
        page.on("pageerror", lambda error: failed.append(str(error)))
        try:
            page.goto(f"http://127.0.0.1:{server.server_port}/check.html")
            end = time.monotonic() + SECONDS
            while time.monotonic() < end and not failed:
                if any(PROOF in line for line in said):
                    return None
                if any("START FAILED" in line for line in said):
                    break
                page.wait_for_timeout(200)
        finally:
            page.close()
            server.shutdown()
            server.server_close()
    return " | ".join((said + failed)[-8:]) or f"no message from the game within {SECONDS} seconds"


def main(folder, names):
    from playwright.sync_api import sync_playwright

    if not names:
        print("::error::No Web template was given to the start check")
        return 1
    bad = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for name in names:
            problem = start(browser, Path(folder, name))
            if problem:
                bad += 1
                print(f"::error::{name} does not start a game in Chromium: {problem}", flush=True)
            else:
                print(f"{name} starts a game in Chromium", flush=True)
        browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
