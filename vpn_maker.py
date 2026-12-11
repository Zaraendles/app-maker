#!/usr/bin/env python3
"""VPN Maker + proxy checker, part of App Maker.

Two things:
1. Proxy checker — you supply/import your own proxy list; the tool tests
   each one (TCP connect + latency, plus SOCKS5/HTTP handshake when the
   scheme is given), removes the dead ones, and keeps a ranked working
   list (fastest first) that the generated app can use.
2. VPN app generator — creates an Android VpnService app project with
   your own app name/icon and the working proxy list baked in as
   assets/proxies.json. All code is plain and readable; there is no
   hidden server of ours — traffic goes to the proxy YOU choose.

Honest limits (also in README):
- Proxies are third-party servers. Your traffic passes through whoever
  runs the proxy; a free/unknown proxy can see and log it. Only use
  proxies you trust. This is not the same as a reputable paid VPN.
- Android asks the user for VPN permission before the tunnel starts.
- The generated project contains the full VpnService + UI + proxy
  selection. Forwarding raw IP packets through a SOCKS5 proxy needs a
  tun2socks native layer; the project README explains this plainly and
  the service code marks exactly where it plugs in. We do not pretend
  a pure-Java stub is a finished tunnel.
- Compiling the APK needs Android SDK + Gradle on a computer.
"""
import json
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app_maker import (AGP_VERSION, COMPILE_SDK, MIN_SDK, TARGET_SDK,
                       app_build_gradle, default_package, icon_background_xml,
                       icon_foreground_xml, launcher_icon_xml, root_build_gradle,
                       settings_gradle, slugify, strings_xml, themes_xml,
                       valid_package, write, GRADLE_PROPERTIES, GITIGNORE, PROGUARD)

# ---------------------------------------------------------------- proxies
PROXY_RE = re.compile(
    r"^(?:(?P<scheme>socks5|socks4|http|https)://)?"
    r"(?:(?P<user>[^:@/]+)(?::(?P<password>[^@/]*))?@)?"
    r"(?P<host>[A-Za-z0-9.\-]+|\[[0-9a-fA-F:]+\]):(?P<port>\d{1,5})$")


def parse_proxy(line: str) -> dict | None:
    """Parse 'host:port', 'socks5://host:port', 'http://user:pass@host:port'."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    m = PROXY_RE.match(line)
    if not m:
        return None
    port = int(m.group("port"))
    if not 1 <= port <= 65535:
        return None
    return {
        "scheme": (m.group("scheme") or "socks5").lower(),
        "host": m.group("host").strip("[]"),
        "port": port,
        "username": m.group("user") or "",
        "password": m.group("password") or "",
        "raw": line,
    }


def parse_proxy_list(text: str) -> list[dict]:
    """Parse a list (one per line, or comma separated). Duplicates removed."""
    seen, out = set(), []
    for chunk in re.split(r"[\n,;]+", text):
        p = parse_proxy(chunk)
        if p:
            key = (p["scheme"], p["host"], p["port"], p["username"])
            if key not in seen:
                seen.add(key)
                out.append(p)
    return out


def _socks5_handshake(sock: socket.socket, proxy: dict) -> bool:
    # Greeting: version 5, offer no-auth (+ user/pass if credentials given)
    methods = b"\x00\x02" if proxy["username"] else b"\x00"
    sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
    reply = sock.recv(2)
    if len(reply) != 2 or reply[0] != 5:
        return False
    if reply[1] == 0x02:  # username/password auth (RFC 1929)
        user = proxy["username"].encode()
        pw = proxy["password"].encode()
        sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pw)]) + pw)
        auth = sock.recv(2)
        return len(auth) == 2 and auth[1] == 0
    return reply[1] == 0x00


def _http_connect_handshake(sock: socket.socket, target_host: str, target_port: int) -> bool:
    req = (f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
           f"Host: {target_host}:{target_port}\r\n\r\n").encode()
    sock.sendall(req)
    data = sock.recv(1024)
    return data.startswith(b"HTTP/1.1 200") or data.startswith(b"HTTP/1.0 200")


def check_proxy(proxy: dict, timeout: float = 5.0,
                target_host: str = "example.com", target_port: int = 80) -> dict:
    """Test one proxy: TCP connect, latency, protocol handshake."""
    result = {**proxy, "alive": False, "latency_ms": None, "error": ""}
    start = time.monotonic()
    try:
        with socket.create_connection((proxy["host"], proxy["port"]), timeout=timeout) as sock:
            sock.settimeout(timeout)
            if proxy["scheme"] == "socks5":
                ok = _socks5_handshake(sock, proxy)
            elif proxy["scheme"] in ("http", "https"):
                ok = _http_connect_handshake(sock, target_host, target_port)
            else:  # socks4 / unknown: TCP connect is all we claim
                ok = True
            result["latency_ms"] = round((time.monotonic() - start) * 1000)
            result["alive"] = bool(ok)
            if not ok:
                result["error"] = "handshake failed"
    except OSError as exc:
        result["error"] = str(exc)[:120]
    return result


def check_proxies(proxies: list[dict], timeout: float = 5.0, workers: int = 20,
                  target_host: str = "example.com", target_port: int = 80) -> dict:
    """Check all, cut the dead, rank the living fastest-first."""
    if not proxies:
        return {"working": [], "dead": [], "checked": 0}
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(proxies)))) as pool:
        results = list(pool.map(
            lambda p: check_proxy(p, timeout, target_host, target_port), proxies))
    working = sorted((r for r in results if r["alive"]),
                     key=lambda r: r["latency_ms"] if r["latency_ms"] is not None else 10**9)
    dead = [r for r in results if not r["alive"]]
    return {"working": working, "dead": dead, "checked": len(results)}


def proxy_url(p: dict) -> str:
    auth = ""
    if p.get("username"):
        auth = p["username"] + (f":{p['password']}" if p.get("password") else "") + "@"
    return f"{p['scheme']}://{auth}{p['host']}:{p['port']}"


def export_working(working: list[dict], out_path: Path) -> None:
    """Save ranked working list as .json (for the app) or .txt (one per line)."""
    out_path = Path(out_path)
    if out_path.suffix == ".json":
        data = [{"scheme": p["scheme"], "host": p["host"], "port": p["port"],
                 "username": p.get("username", ""), "password": p.get("password", ""),
                 "latency_ms": p.get("latency_ms")} for p in working]
        write(out_path, json.dumps(data, indent=2) + "\n")
    else:
        write(out_path, "\n".join(proxy_url(p) for p in working) + ("\n" if working else ""))


# ---------------------------------------------------------------- VPN project
def vpn_manifest() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-permission android:name="android.permission.INTERNET" />
    <uses-permission android:name="android.permission.ACCESS_NETWORK_STATE" />
    <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />

    <application
        android:allowBackup="true"
        android:icon="@mipmap/ic_launcher"
        android:label="@string/app_name"
        android:roundIcon="@mipmap/ic_launcher_round"
        android:supportsRtl="true"
        android:theme="@style/Theme.App">
        <activity
            android:name=".MainActivity"
            android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
        <service
            android:name=".MyVpnService"
            android:exported="false"
            android:permission="android.permission.BIND_VPN_SERVICE">
            <intent-filter>
                <action android:name="android.net.VpnService" />
            </intent-filter>
        </service>
    </application>
</manifest>
"""


def vpn_service_java(package: str) -> str:
    return f"""package {package};

import android.content.Intent;
import android.net.VpnService;
import android.os.ParcelFileDescriptor;
import android.util.Log;

import java.io.FileInputStream;
import java.io.IOException;

/**
 * VPN tunnel service.
 *
 * Transparent by design: the proxy server comes from assets/proxies.json
 * (the list YOU checked with App Maker). There is no hidden server.
 *
 * Honest engineering note: Android gives this service raw IP packets
 * from the TUN interface. Sending those packets through a SOCKS5 proxy
 * needs a tun2socks native layer (e.g. badvpn-tun2socks or hev-socks5-tunnel)
 * compiled with the NDK. The marked spot below is exactly where that
 * layer plugs in. Until it is added, the tunnel interface is created
 * and packets are read and counted, but not forwarded — the app says
 * so in its UI instead of pretending.
 */
public class MyVpnService extends VpnService {{
    private static final String TAG = "MyVpnService";
    public static final String EXTRA_PROXY_HOST = "proxy_host";
    public static final String EXTRA_PROXY_PORT = "proxy_port";
    public static final String ACTION_STOP = "STOP";

    private ParcelFileDescriptor tunInterface;
    private Thread packetThread;
    private volatile boolean running = false;

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {{
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {{
            stopTunnel();
            stopSelf();
            return START_NOT_STICKY;
        }}
        String host = intent != null ? intent.getStringExtra(EXTRA_PROXY_HOST) : "";
        int port = intent != null ? intent.getIntExtra(EXTRA_PROXY_PORT, 1080) : 1080;
        startTunnel(host, port);
        return START_STICKY;
    }}

    private void startTunnel(String proxyHost, int proxyPort) {{
        if (running) return;
        Builder builder = new Builder();
        builder.setSession(getString(R.string.app_name));
        builder.addAddress("10.8.0.2", 24);
        builder.addRoute("0.0.0.0", 0);
        builder.addDnsServer("1.1.1.1");
        builder.setMtu(1500);
        // The proxy connection itself must bypass the tunnel:
        // protect() is called on the proxy socket by the tun2socks layer.
        tunInterface = builder.establish();
        if (tunInterface == null) {{
            Log.e(TAG, "VPN permission not granted");
            stopSelf();
            return;
        }}
        running = true;
        Log.i(TAG, "Tunnel up, proxy " + proxyHost + ":" + proxyPort);
        packetThread = new Thread(() -> packetLoop(proxyHost, proxyPort), "vpn-packets");
        packetThread.start();
    }}

    private void packetLoop(String proxyHost, int proxyPort) {{
        byte[] buffer = new byte[32767];
        long packets = 0;
        try (FileInputStream in = new FileInputStream(tunInterface.getFileDescriptor())) {{
            while (running) {{
                int length = in.read(buffer);
                if (length > 0) {{
                    packets++;
                    // === tun2socks plugs in here ===
                    // Forward buffer[0..length] through the SOCKS5 proxy
                    // at proxyHost:proxyPort and write replies back to
                    // the TUN output stream. See project README.
                }}
            }}
        }} catch (IOException e) {{
            if (running) Log.e(TAG, "Packet loop ended", e);
        }}
        Log.i(TAG, "Tunnel closed after " + packets + " packets");
    }}

    private void stopTunnel() {{
        running = false;
        if (packetThread != null) packetThread.interrupt();
        if (tunInterface != null) {{
            try {{ tunInterface.close(); }} catch (IOException ignored) {{}}
            tunInterface = null;
        }}
    }}

    @Override
    public void onDestroy() {{
        stopTunnel();
        super.onDestroy();
    }}

    @Override
    public void onRevoke() {{
        stopTunnel();
        stopSelf();
    }}
}}
"""


def vpn_activity_java(package: str) -> str:
    return f"""package {package};

import android.app.Activity;
import android.content.Intent;
import android.net.VpnService;
import android.os.Bundle;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.ArrayList;
import java.util.List;

/**
 * Simple honest UI: shows the checked proxy list from assets/proxies.json,
 * lets the user pick one, asks Android for VPN permission, and starts
 * MyVpnService with that proxy. No hidden server, nothing phoned home.
 */
public class MainActivity extends Activity {{
    private static final int VPN_REQUEST_CODE = 1001;
    private final List<String> labels = new ArrayList<>();
    private final List<String> hosts = new ArrayList<>();
    private final List<Integer> ports = new ArrayList<>();
    private int selected = 0;
    private TextView status;

    @Override
    protected void onCreate(Bundle savedInstanceState) {{
        super.onCreate(savedInstanceState);
        loadProxies();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = 48;
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText(getString(R.string.app_name));
        title.setTextSize(24);
        root.addView(title);

        status = new TextView(this);
        status.setText(labels.isEmpty()
                ? "No proxies in assets/proxies.json yet. Run App Maker's proxy checker and rebuild."
                : "Pick a server, then tap Connect. Android will ask for VPN permission.");
        root.addView(status);

        ListView list = new ListView(this);
        list.setAdapter(new ArrayAdapter<>(this,
                android.R.layout.simple_list_item_single_choice, labels));
        list.setChoiceMode(ListView.CHOICE_MODE_SINGLE);
        if (!labels.isEmpty()) list.setItemChecked(0, true);
        list.setOnItemClickListener((parent, view, position, id) -> selected = position);
        root.addView(list, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        Button connect = new Button(this);
        connect.setText("Connect");
        connect.setOnClickListener(v -> requestVpnPermission());
        root.addView(connect);

        Button disconnect = new Button(this);
        disconnect.setText("Disconnect");
        disconnect.setOnClickListener(v -> {{
            Intent stop = new Intent(this, MyVpnService.class);
            stop.setAction(MyVpnService.ACTION_STOP);
            startService(stop);
            status.setText("Disconnected.");
        }});
        root.addView(disconnect);

        setContentView(root);
    }}

    private void loadProxies() {{
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(getAssets().open("proxies.json")))) {{
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = reader.readLine()) != null) sb.append(line);
            JSONArray array = new JSONArray(sb.toString());
            for (int i = 0; i < array.length(); i++) {{
                JSONObject p = array.getJSONObject(i);
                String host = p.getString("host");
                int port = p.getInt("port");
                String scheme = p.optString("scheme", "socks5");
                int latency = p.optInt("latency_ms", -1);
                hosts.add(host);
                ports.add(port);
                labels.add(scheme + "://" + host + ":" + port
                        + (latency >= 0 ? "  (" + latency + " ms)" : ""));
            }}
        }} catch (Exception e) {{
            // Empty list; the status text explains what to do.
        }}
    }}

    private void requestVpnPermission() {{
        if (hosts.isEmpty()) {{
            Toast.makeText(this, "No proxy selected", Toast.LENGTH_SHORT).show();
            return;
        }}
        Intent prepare = VpnService.prepare(this);
        if (prepare != null) {{
            startActivityForResult(prepare, VPN_REQUEST_CODE);
        }} else {{
            startVpn();
        }}
    }}

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {{
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == VPN_REQUEST_CODE && resultCode == RESULT_OK) {{
            startVpn();
        }} else if (requestCode == VPN_REQUEST_CODE) {{
            status.setText("VPN permission denied. The tunnel cannot start without it.");
        }}
    }}

    private void startVpn() {{
        Intent intent = new Intent(this, MyVpnService.class);
        intent.putExtra(MyVpnService.EXTRA_PROXY_HOST, hosts.get(selected));
        intent.putExtra(MyVpnService.EXTRA_PROXY_PORT, ports.get(selected));
        startService(intent);
        status.setText("Connecting via " + labels.get(selected));
    }}
}}
"""


def vpn_readme(app_name: str) -> str:
    return f"""# {app_name} — VPN app project

Generated by App Maker. Your name, your icon, your proxy list —
the code is plain Java you can read. There is no hidden server.

## What is inside
- `MainActivity` — server list from `assets/proxies.json`, Connect /
  Disconnect, Android VPN permission request.
- `MyVpnService` — creates the TUN tunnel (10.8.0.2/24, default route,
  DNS 1.1.1.1) and reads packets.
- `assets/proxies.json` — the working proxies App Maker checked for
  you, fastest first. Re-run the checker any time and replace this file.

## Honest limits — read this
1. **A proxy is not a reputable VPN.** Your traffic passes through
   whoever runs the proxy server. Free/unknown proxies can log or
   tamper with traffic. Only use proxies you trust, and never send
   passwords through a proxy you do not control.
2. **Packet forwarding needs a tun2socks native layer.** Android hands
   raw IP packets to the VpnService; pushing them through SOCKS5 needs
   a native component (badvpn-tun2socks / hev-socks5-tunnel) built with
   the Android NDK. `MyVpnService.packetLoop` marks the exact spot.
   Until that layer is added, the tunnel comes up but traffic is not
   forwarded — this project does not pretend otherwise.
3. **Android asks for VPN permission** the first time; the user can
   revoke it any time in Settings.
4. **Building the APK needs Android SDK + Gradle** on a computer
   (Android Studio). See BUILD.md.

## Updating the server list
```bash
python3 app_maker.py proxy-check proxies.txt --out app/src/main/assets/proxies.json
```
Dead proxies are removed automatically; the rest are ranked by latency.
"""


def generate_vpn_project(out_dir: Path, app_name: str, package: str,
                         working_proxies: list[dict] | None = None) -> dict:
    if not valid_package(package):
        raise ValueError(f"Invalid package id: {package} (example: com.example.myvpn)")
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
    write(main / "AndroidManifest.xml", vpn_manifest())
    write(java_dir / "MainActivity.java", vpn_activity_java(package))
    write(java_dir / "MyVpnService.java", vpn_service_java(package))
    write(res / "values" / "strings.xml", strings_xml(app_name))
    write(res / "values" / "themes.xml", themes_xml())
    write(res / "drawable" / "ic_launcher_background.xml", icon_background_xml())
    write(res / "drawable" / "ic_launcher_foreground.xml", icon_foreground_xml())
    write(res / "mipmap-anydpi-v26" / "ic_launcher.xml", launcher_icon_xml())
    write(res / "mipmap-anydpi-v26" / "ic_launcher_round.xml", launcher_icon_xml())

    proxies = working_proxies or []
    export_working(proxies, main / "assets" / "proxies.json")
    write(out_dir / "README.md", vpn_readme(app_name))
    from app_maker import build_instructions
    write(out_dir / "BUILD.md", build_instructions(app_name))

    info = {
        "app_name": app_name,
        "package": package,
        "mode": "vpn",
        "proxies_included": len(proxies),
        "project_dir": str(out_dir),
        "generated_by": "App Maker VPN Maker",
    }
    write(out_dir / "app-maker.json", json.dumps(info, indent=2) + "\n")
    return info
