#!/usr/bin/env python3
"""Tests for App Maker project generation. Run: python3 tests/test_app_maker.py"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app_maker as am

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name}")


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)

    # --- HTML mode ---
    html = tmp / "site"
    (html / "css").mkdir(parents=True)
    (html / "index.html").write_text("<h1>hi</h1>")
    (html / "css" / "style.css").write_text("body{}")
    out = tmp / "hello-app"
    info = am.generate_project(out, "Hello App", "com.example.hello",
                               html_dir=html, splash=True)
    check("html mode recorded", info["mode"] == "html")
    check("html files copied count", info["html_files_copied"] == 2)
    check("index in assets", (out / "app/src/main/assets/index.html").is_file())
    check("css in assets", (out / "app/src/main/assets/css/style.css").is_file())
    check("manifest exists", (out / "app/src/main/AndroidManifest.xml").is_file())
    manifest = (out / "app/src/main/AndroidManifest.xml").read_text()
    check("html app needs no internet permission", "INTERNET" not in manifest)
    activity = (out / "app/src/main/java/com/example/hello/MainActivity.java").read_text()
    check("activity loads asset index", "file:///android_asset/index.html" in activity)
    check("splash code present", "splashView" in activity)
    check("settings.gradle", (out / "settings.gradle").is_file())
    check("app build.gradle has package",
          "com.example.hello" in (out / "app/build.gradle").read_text())
    check("icon files", (out / "app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml").is_file())
    check("app name in strings",
          "Hello App" in (out / "app/src/main/res/values/strings.xml").read_text())
    meta = json.loads((out / "app-maker.json").read_text())
    check("metadata json", meta["package"] == "com.example.hello")
    check("BUILD.md written", (out / "BUILD.md").is_file())

    # --- Website mode ---
    out2 = tmp / "web-app"
    info2 = am.generate_project(out2, "My Site", "com.example.mysite",
                                url="https://example.com", fullscreen=True)
    check("website mode recorded", info2["mode"] == "website")
    manifest2 = (out2 / "app/src/main/AndroidManifest.xml").read_text()
    check("website app has internet permission", "INTERNET" in manifest2)
    check("fullscreen theme", "Theme.App.Fullscreen" in manifest2)
    activity2 = (out2 / "app/src/main/java/com/example/mysite/MainActivity.java").read_text()
    check("activity loads URL", "https://example.com" in activity2)
    check("no splash by default", "splashView" not in activity2)

    # --- Validation ---
    for name, fn in [
        ("rejects missing index.html",
         lambda: am.generate_project(tmp / "x1", "X", "com.example.x", html_dir=tmp)),
        ("rejects bad package",
         lambda: am.generate_project(tmp / "x2", "X", "Bad Package!", url="https://e.com")),
        ("rejects bad url",
         lambda: am.generate_project(tmp / "x3", "X", "com.example.x", url="example.com")),
        ("rejects both sources",
         lambda: am.generate_project(tmp / "x4", "X", "com.example.x",
                                     html_dir=html, url="https://e.com")),
        ("rejects no source",
         lambda: am.generate_project(tmp / "x5", "X", "com.example.x")),
    ]:
        try:
            fn()
            check(name, False)
        except ValueError:
            check(name, True)

    # --- Helpers ---
    check("default package", am.default_package("Hello App") == "com.example.helloapp")
    check("slugify", am.slugify("My Cool App!") == "my-cool-app")
    check("valid package true", am.valid_package("com.example.app"))
    check("valid package false", not am.valid_package("com.example.App"))

    # --- Build honesty: no SDK here must not fake an APK ---
    result = am.try_build(out)
    check("try_build never fakes success",
          result["built"] is False or Path(result["apk"]).is_file())

    # --- CLI end-to-end (generation only) ---
    rc = am.main(["html", str(html), "--name", "CLI App", "--out", str(tmp / "cli-app")])
    check("CLI html returns 0", rc == 0)
    check("CLI project generated", (tmp / "cli-app/app-maker.json").is_file())
    rc = am.main(["website", "https://example.com", "--name", "CLI Web",
                  "--out", str(tmp / "cli-web")])
    check("CLI website returns 0", rc == 0)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
