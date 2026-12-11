#!/usr/bin/env python3
"""App Maker — HTML-to-APK and Website-to-APK converter.

Generates a complete Android WebView wrapper project from either:
  * a local HTML folder  (your index.html + css/js/images), or
  * a website URL        (the app opens that site in a WebView).

If the Android SDK + Gradle are installed, it also builds the APK.
If not, it leaves a ready-to-build project and prints the exact steps.

Pure Python standard library. Works in Termux for project generation;
building the APK itself needs a computer with Android SDK (or Android
Studio), because Google does not ship the SDK for Termux/ARM phones.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

VERSION = "1.0.0"
AGP_VERSION = "8.5.2"
COMPILE_SDK = 34
MIN_SDK = 24
TARGET_SDK = 34


# ---------------------------------------------------------------- helpers
def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "my-app"


def valid_package(pkg: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+", pkg))


def default_package(app_name: str) -> str:
    part = re.sub(r"[^a-z0-9]", "", app_name.lower()) or "myapp"
    if part[0].isdigit():
        part = "app" + part
    return f"com.example.{part}"


def xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------- templates
def settings_gradle(app_name: str) -> str:
    return f"""pluginManagement {{
    repositories {{
        google()
        mavenCentral()
        gradlePluginPortal()
    }}
}}
dependencyResolutionManagement {{
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {{
        google()
        mavenCentral()
    }}
}}
rootProject.name = "{slugify(app_name)}"
include ':app'
"""


def root_build_gradle() -> str:
    return f"""plugins {{
    id 'com.android.application' version '{AGP_VERSION}' apply false
}}
"""


def app_build_gradle(package: str) -> str:
    return f"""plugins {{
    id 'com.android.application'
}}

android {{
    namespace '{package}'
    compileSdk {COMPILE_SDK}

    defaultConfig {{
        applicationId "{package}"
        minSdk {MIN_SDK}
        targetSdk {TARGET_SDK}
        versionCode 1
        versionName "1.0"
    }}

    buildTypes {{
        release {{
            minifyEnabled false
            proguardFiles getDefaultProguardFile('proguard-android-optimize.txt'), 'proguard-rules.pro'
        }}
    }}
    compileOptions {{
        sourceCompatibility JavaVersion.VERSION_17
        targetCompatibility JavaVersion.VERSION_17
    }}
}}
"""


def manifest_xml(package: str, needs_internet: bool, fullscreen: bool) -> str:
    internet = ('    <uses-permission android:name="android.permission.INTERNET" />\n'
                '    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />\n'
                if needs_internet else "")
    theme = "@style/Theme.App.Fullscreen" if fullscreen else "@style/Theme.App"
    return f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
{internet}
    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:roundIcon="@mipmap/ic_launcher_round"
        android:supportsRtl="true"
        android:theme="{theme}"
        android:usesCleartextTraffic="true">
        <activity
            android:name=".MainActivity"
            android:configChanges="orientation|screenSize|keyboardHidden"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""


def main_activity_java(package: str, start_url: str, splash: bool) -> str:
    splash_code = ""
    if splash:
        splash_code = """
        // Simple splash: show the app name for a moment, then load.
        TextView splashView = new TextView(this);
        splashView.setText(getString(R.string.app_name));
        splashView.setTextSize(26);
        splashView.setGravity(Gravity.CENTER);
        setContentView(splashView);
        new Handler(Looper.getMainLooper()).postDelayed(this::showWebView, 1200);
"""
    body = (splash_code + """
    }

    private void showWebView() {
""" if splash else "")
    return f"""package {package};

import android.annotation.SuppressLint;
import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.TextView;

public class MainActivity extends Activity {{
    private WebView webView;
    private static final String START_URL = "{start_url}";

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);{body}
        webView = new WebView(this);
        setContentView(webView);
        setupWebView();
        if (savedInstanceState != null) {{
            webView.restoreState(savedInstanceState);
        }} else {{
            webView.loadUrl(START_URL);
        }}
    }}

    @SuppressLint("SetJavaScriptEnabled")
    private void setupWebView() {{
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setBuiltInZoomControls(false);
        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient());
    }}

    @Override
    protected void onSaveInstanceState(Bundle outState) {{
        super.onSaveInstanceState(outState);
        if (webView != null) webView.saveState(outState);
    }}

    @Override
    public void onBackPressed() {{
        if (webView != null && webView.canGoBack()) {{
            webView.goBack();
        }} else {{
            super.onBackPressed();
        }}
    }}
}}
"""


def strings_xml(app_name: str) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">{xml_escape(app_name)}</string>
</resources>
"""


def themes_xml() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
<resources>
    <style name="Theme.App" parent="android:Theme.Material.Light.NoActionBar">
        <item name="android:windowBackground">@android:color/white</item>
    </style>
    <style name="Theme.App.Fullscreen" parent="android:Theme.Material.Light.NoActionBar.Fullscreen">
        <item name="android:windowBackground">@android:color/white</item>
    </style>
</resources>
"""


def launcher_icon_xml() -> str:
    # Adaptive icon: teal background + white foreground shape (vector, no PNG needed).
    return """<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@drawable/ic_launcher_background" />
    <foreground android:drawable="@drawable/ic_launcher_foreground" />
</adaptive-icon>
"""


def icon_background_xml() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">
    <solid android:color="#0F766E" />
</shape>
"""


def icon_foreground_xml() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp" android:height="108dp"
    android:viewportWidth="108" android:viewportHeight="108">
    <path android:fillColor="#FFFFFF"
        android:pathData="M54,30 L78,54 L54,78 L30,54 Z" />
    <path android:fillColor="#0F766E"
        android:pathData="M54,42 L66,54 L54,66 L42,54 Z" />
</vector>
"""


GRADLE_PROPERTIES = """org.gradle.jvmargs=-Xmx2048m -Dfile.encoding=UTF-8
android.useAndroidX=true
android.nonTransitiveRClass=true
"""

PROGUARD = "# Add project specific ProGuard rules here.\n"

GITIGNORE = """.gradle/
build/
app/build/
local.properties
*.iml
.idea/
"""


# ---------------------------------------------------------------- generator
def generate_project(out_dir: Path, app_name: str, package: str,
                     html_dir: Path | None = None, url: str | None = None,
                     fullscreen: bool = False, splash: bool = False) -> dict:
    if bool(html_dir) == bool(url):
        raise ValueError("Give exactly one of html_dir or url.")
    if not valid_package(package):
        raise ValueError(f"Invalid package id: {package} (example: com.example.myapp)")
    if html_dir:
        html_dir = Path(html_dir)
        if not (html_dir / "index.html").is_file():
            raise ValueError(f"No index.html found in {html_dir}")
        start_url = "file:///android_asset/index.html"
        needs_internet = False
    else:
        if not re.match(r"^https?://", url):
            raise ValueError("URL must start with http:// or https://")
        start_url = url
        needs_internet = True

    out_dir = Path(out_dir)
    app = out_dir / "app"
    main = app / "src" / "main"
    java_dir = main / "java" / Path(*package.split("."))
    res = main / "res"

    write(out_dir / "settings.gradle", settings_gradle(app_name))
    write(out_dir / "build.gradle", root_build_gradle())
    write(out_dir / "gradle.properties", GRADLE_PROPERTIES)
    write(out_dir / ".gitignore", GITIGNORE)
    write(app / "build.gradle", app_build_gradle(package))
    write(app / "proguard-rules.pro", PROGUARD)
    write(main / "AndroidManifest.xml", manifest_xml(package, needs_internet, fullscreen))
    write(java_dir / "MainActivity.java", main_activity_java(package, start_url, splash))
    write(res / "values" / "strings.xml", strings_xml(app_name))
    write(res / "values" / "themes.xml", themes_xml())
    write(res / "drawable" / "ic_launcher_background.xml", icon_background_xml())
    write(res / "drawable" / "ic_launcher_foreground.xml", icon_foreground_xml())
    for folder in ("mipmap-anydpi-v26",):
        write(res / folder / "ic_launcher.xml", launcher_icon_xml())
        write(res / folder / "ic_launcher_round.xml", launcher_icon_xml())

    copied = 0
    if html_dir:
        assets = main / "assets"
        for src in sorted(html_dir.rglob("*")):
            if src.is_file():
                dst = assets / src.relative_to(html_dir)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                copied += 1

    info = {
        "app_name": app_name,
        "package": package,
        "mode": "html" if html_dir else "website",
        "start_url": start_url,
        "fullscreen": fullscreen,
        "splash": splash,
        "html_files_copied": copied,
        "project_dir": str(out_dir),
        "generated_by": f"App Maker {VERSION}",
    }
    write(out_dir / "app-maker.json", json.dumps(info, indent=2) + "\n")
    write(out_dir / "BUILD.md", build_instructions(app_name))
    return info


def build_instructions(app_name: str) -> str:
    return f"""# Building {app_name}.apk

## Option A — Android Studio (easiest)
1. Open this folder in Android Studio.
2. Let Gradle sync finish.
3. Menu: Build > Build App Bundle(s) / APK(s) > Build APK(s).
4. APK appears in `app/build/outputs/apk/debug/app-debug.apk`.

## Option B — Command line
You need JDK 17, the Android SDK, and Gradle (or generate the wrapper
once with `gradle wrapper`).

```bash
export ANDROID_HOME=$HOME/Android/Sdk   # your SDK path
./gradlew assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk
```

## Honest note about Termux
Project generation works in Termux. Compiling an APK needs the Android
SDK + Gradle, which Google does not provide for ARM phones, so the
build step needs a computer (or a cloud build service). The generated
project is standard — any Android Studio can open and build it.

## Release / Play Store
For a signed release build: Build > Generate Signed App Bundle in
Android Studio and create your own keystore. Keep the keystore safe —
you need the same key for every update.
"""


# ---------------------------------------------------------------- build
def find_sdk() -> Path | None:
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(env) and Path(os.environ[env]).is_dir():
            return Path(os.environ[env])
    for guess in (Path.home() / "Android" / "Sdk",
                  Path("/opt/android-sdk"),
                  Path("/usr/lib/android-sdk")):
        if guess.is_dir():
            return guess
    return None


def try_build(project_dir: Path) -> dict:
    """Build APK if SDK + Gradle wrapper/gradle exist. Never fakes success."""
    sdk = find_sdk()
    gradlew = project_dir / "gradlew"
    gradle = shutil.which("gradle")
    if not sdk:
        return {"built": False, "reason": "Android SDK not found (set ANDROID_HOME)."}
    if not gradlew.is_file() and not gradle:
        return {"built": False, "reason": "Gradle not found and no gradlew in project."}
    if not shutil.which("java"):
        return {"built": False, "reason": "Java (JDK 17) not found."}

    write(project_dir / "local.properties", f"sdk.dir={sdk}\n")
    cmd = [str(gradlew), "assembleDebug"] if gradlew.is_file() else [gradle, "assembleDebug"]
    proc = subprocess.run(cmd, cwd=project_dir, capture_output=True, text=True, timeout=1800)
    apk = project_dir / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
    if proc.returncode == 0 and apk.is_file():
        return {"built": True, "apk": str(apk), "size_bytes": apk.stat().st_size}
    tail = (proc.stdout + proc.stderr)[-2000:]
    return {"built": False, "reason": "Gradle build failed.", "log_tail": tail}


# ---------------------------------------------------------------- dashboard
DASHBOARD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>App Maker</title>
<style>
body{font-family:system-ui,sans-serif;background:#f6f4ef;color:#1c2420;margin:0;padding:24px}
.card{max-width:560px;margin:0 auto;background:#fff;border:1px solid #e3ded2;border-radius:14px;padding:22px}
h1{font-size:22px;margin:0 0 4px} p.sub{color:#5b665f;margin:0 0 18px;font-size:14px}
label{display:block;font-size:13px;font-weight:600;margin:14px 0 5px}
input[type=text]{width:100%;box-sizing:border-box;padding:10px;border:1px solid #cfc9b8;border-radius:9px;font-size:15px}
.row{display:flex;gap:18px;margin-top:14px;font-size:14px}
button{margin-top:20px;width:100%;padding:12px;border:0;border-radius:10px;background:#0f766e;color:#fff;font-size:16px;font-weight:600;cursor:pointer}
pre{background:#10201c;color:#c8f2e4;padding:14px;border-radius:10px;overflow:auto;font-size:13px;white-space:pre-wrap}
.note{font-size:13px;color:#5b665f;margin-top:14px;line-height:1.5}
</style></head><body>
<div class="card">
<h1>App Maker</h1>
<p class="sub">Turn an HTML folder or a website into an Android app project.</p>
<form id="f">
<label>App name</label><input type="text" name="app_name" value="My App" required>
<label>Package id (optional)</label><input type="text" name="package" placeholder="com.example.myapp">
<label>HTML folder on this device (path)</label><input type="text" name="html_dir" placeholder="/path/to/my-html">
<label>…or website URL</label><input type="text" name="url" placeholder="https://example.com">
<label>Output folder</label><input type="text" name="out" value="output/my-app">
<div class="row">
<label style="margin:0"><input type="checkbox" name="fullscreen"> Fullscreen</label>
<label style="margin:0"><input type="checkbox" name="splash"> Splash screen</label>
<label style="margin:0"><input type="checkbox" name="build"> Build APK if SDK found</label>
</div>
<button type="submit">Make my app project</button>
</form>
<pre id="result" hidden></pre>
<p class="note">Honest note: making the project works anywhere, including Termux.
Compiling the final APK needs the Android SDK + Gradle on a computer —
if they are present here, ticking “Build APK” builds it for you.</p>
</div>
<script>
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const box = document.getElementById('result');
  box.hidden = false; box.textContent = 'Working…';
  const data = Object.fromEntries(new FormData(e.target).entries());
  const r = await fetch('/make', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(data)});
  box.textContent = JSON.stringify(await r.json(), null, 2);
});
</script>
</body></html>
"""


def run_dashboard(port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = DASHBOARD_HTML.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404); self.end_headers()

        def do_POST(self):
            if self.path != "/make":
                self.send_response(404); self.end_headers(); return
            length = int(self.headers.get("Content-Length", 0))
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
                app_name = (data.get("app_name") or "My App").strip()
                package = (data.get("package") or "").strip() or default_package(app_name)
                info = generate_project(
                    Path(data.get("out") or f"output/{slugify(app_name)}"),
                    app_name, package,
                    html_dir=Path(data["html_dir"]) if data.get("html_dir") else None,
                    url=data.get("url") or None,
                    fullscreen=bool(data.get("fullscreen")),
                    splash=bool(data.get("splash")),
                )
                result = {"ok": True, **info}
                if data.get("build"):
                    result["build"] = try_build(Path(info["project_dir"]))
                else:
                    result["next"] = "Project ready. See BUILD.md inside it to compile the APK."
            except Exception as exc:  # report plainly, never crash the server
                result = {"ok": False, "error": str(exc)}
            body = json.dumps(result, indent=2).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    print(f"App Maker dashboard: http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="app-maker",
        description="HTML-to-APK / Website-to-APK converter (Android WebView wrapper).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name, help_text in (("html", "Make an app from a local HTML folder"),
                            ("website", "Make an app from a website URL")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("source", help="HTML folder path" if name == "html" else "Website URL")
        p.add_argument("--name", default="My App", help="App name shown on the phone")
        p.add_argument("--package", default="", help="Package id, e.g. com.example.myapp")
        p.add_argument("--out", default="", help="Output project folder")
        p.add_argument("--fullscreen", action="store_true")
        p.add_argument("--splash", action="store_true")
        p.add_argument("--build", action="store_true",
                       help="Build the APK too (needs Android SDK + Gradle)")

    p = sub.add_parser("dashboard", help="Open the small web dashboard")
    p.add_argument("--port", type=int, default=8970)

    p = sub.add_parser("proxy-check",
                       help="Check your proxy list, cut dead ones, rank the working ones")
    p.add_argument("source", help="Proxy list file (one per line) or '-' for stdin")
    p.add_argument("--out", default="working-proxies.json",
                   help="Where to save the working list (.json or .txt)")
    p.add_argument("--timeout", type=float, default=5.0)

    p = sub.add_parser("vpn", help="Make a VPN app project (your name, your proxy list)")
    p.add_argument("--name", default="My VPN", help="App name shown on the phone")
    p.add_argument("--package", default="", help="Package id, e.g. com.example.myvpn")
    p.add_argument("--out", default="", help="Output project folder")
    p.add_argument("--proxies", default="",
                   help="Proxy list file: checked first, only working ones go into the app")
    p.add_argument("--build", action="store_true",
                   help="Build the APK too (needs Android SDK + Gradle)")

    sub.add_parser("check", help="Check whether APK building is possible here")

    args = parser.parse_args(argv)

    if args.cmd == "dashboard":
        run_dashboard(args.port)
        return 0
    if args.cmd in ("proxy-check", "vpn"):
        import vpn_maker
        if args.cmd == "proxy-check":
            text = sys.stdin.read() if args.source == "-" else Path(args.source).read_text()
            proxies = vpn_maker.parse_proxy_list(text)
            print(f"Checking {len(proxies)} proxies…")
            report = vpn_maker.check_proxies(proxies, timeout=args.timeout)
            for p in report["working"]:
                print(f"  ✅ {vpn_maker.proxy_url(p)}  {p['latency_ms']} ms")
            for p in report["dead"]:
                print(f"  ❌ {vpn_maker.proxy_url(p)}  dead ({p['error'] or 'no reply'})")
            vpn_maker.export_working(report["working"], Path(args.out))
            print(f"Working: {len(report['working'])}/{report['checked']} "
                  f"— saved ranked list to {args.out}, dead ones removed.")
            return 0
        # vpn
        package = args.package or default_package(args.name)
        out = Path(args.out or f"output/{slugify(args.name)}")
        working = []
        if args.proxies:
            proxies = vpn_maker.parse_proxy_list(Path(args.proxies).read_text())
            print(f"Checking {len(proxies)} proxies before putting them in the app…")
            report = vpn_maker.check_proxies(proxies)
            working = report["working"]
            print(f"  {len(working)} working, {len(report['dead'])} dead (removed).")
        try:
            info = vpn_maker.generate_vpn_project(out, args.name, package, working)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"✅ VPN project ready: {info['project_dir']}")
        print(f"   App: {info['app_name']}  Package: {info['package']}  "
              f"Working proxies inside: {info['proxies_included']}")
        print("   Read README.md in the project — honest limits are written there.")
        if args.build:
            result = try_build(out)
            if result["built"]:
                print(f"✅ APK built: {result['apk']} ({result['size_bytes']} bytes)")
            else:
                print(f"⚠️  APK not built: {result['reason']}")
                print(f"   Build it later with the steps in {out}/BUILD.md")
        else:
            print(f"   To compile the APK, follow {out}/BUILD.md")
        return 0
    if args.cmd == "check":
        sdk = find_sdk()
        print(f"Android SDK : {sdk or 'NOT FOUND'}")
        print(f"Gradle      : {shutil.which('gradle') or 'NOT FOUND'}")
        print(f"Java        : {shutil.which('java') or 'NOT FOUND'}")
        print("Project generation: always works (pure Python).")
        print("APK building      : " + ("possible here." if sdk else
              "needs a computer with Android SDK / Android Studio."))
        return 0

    package = args.package or default_package(args.name)
    out = Path(args.out or f"output/{slugify(args.name)}")
    try:
        info = generate_project(
            out, args.name, package,
            html_dir=Path(args.source) if args.cmd == "html" else None,
            url=args.source if args.cmd == "website" else None,
            fullscreen=args.fullscreen, splash=args.splash)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"✅ Project ready: {info['project_dir']}")
    print(f"   App: {info['app_name']}  Package: {info['package']}  Mode: {info['mode']}")
    if info["html_files_copied"]:
        print(f"   HTML files copied into the app: {info['html_files_copied']}")
    if args.build:
        result = try_build(out)
        if result["built"]:
            print(f"✅ APK built: {result['apk']} ({result['size_bytes']} bytes)")
        else:
            print(f"⚠️  APK not built: {result['reason']}")
            print(f"   Build it later with the steps in {out}/BUILD.md")
            if result.get("log_tail"):
                print(result["log_tail"])
    else:
        print(f"   To compile the APK, follow {out}/BUILD.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
